"""Google Places API (New): resolve place, fetch reviews, filter in code, cache per location."""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from field_audit.core.schemas import Location, Review, ReviewsSource, TenantConfig
from field_audit.metrics import Metrics
from field_audit.settings import CACHE_DIR, FIXTURES_DIR

FIXTURE_PATH = FIXTURES_DIR / "cached_reviews.json"
PLACES_BASE = "https://places.googleapis.com/v1"
CACHE_TTL = timedelta(hours=24)
WINDOW = timedelta(days=90)
MAX_RATING = 3
TIMEOUT = 15.0

SOURCE_LABELS: dict[str, str] = {
    "live": "Live Google reviews",
    "cache": "Google reviews (cached within the last 24 hours)",
    "demo_fixture": "Demo data: a saved snapshot of Google reviews, not fetched live",
    "unavailable": "No reviews available",
}

ReviewsResult = tuple[list[Review], str, ReviewsSource]   # (reviews, sample-size text, source)


class PlacesError(RuntimeError):
    pass


def _cache_dir(tenant_id: str, location_id: str) -> Path:
    path = CACHE_DIR / tenant_id / location_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _api_key() -> str:
    key = os.getenv("GOOGLE_PLACES_API_KEY")
    if not key:
        raise PlacesError("GOOGLE_PLACES_API_KEY is not set")
    return key


def resolve_place_id(tenant: TenantConfig, location: Location, metrics: Metrics) -> str:
    """Text Search once, then reuse the saved place_id from the location cache."""
    if location.place_id:
        return location.place_id
    place_file = _cache_dir(tenant.tenant_id, location.location_id) / "place.json"
    if place_file.exists():
        return json.loads(place_file.read_text(encoding="utf-8"))["place_id"]

    query = f"{location.name}, {location.address}"
    with metrics.track("places", "text_search", cache_hit=False):
        response = httpx.post(
            f"{PLACES_BASE}/places:searchText",
            headers={
                "X-Goog-Api-Key": _api_key(),
                "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress",
            },
            json={"textQuery": query},
            timeout=TIMEOUT,
        )
    if response.status_code != 200:
        raise PlacesError(f"Text Search failed ({response.status_code}): {response.text[:300]}")
    places = response.json().get("places", [])
    if not places:
        raise PlacesError(f"No Google listing found for {query!r}")
    place = places[0]
    place_file.write_text(
        json.dumps({
            "place_id": place["id"],
            "display_name": place.get("displayName", {}).get("text"),
            "formatted_address": place.get("formattedAddress"),
            "resolved_at": datetime.now(timezone.utc).isoformat(),
        }, indent=2),
        encoding="utf-8",
    )
    return place["id"]


def fetch_place_details(place_id: str, metrics: Metrics) -> dict:
    with metrics.track("places", "place_details", cache_hit=False):
        response = httpx.get(
            f"{PLACES_BASE}/places/{place_id}",
            headers={
                "X-Goog-Api-Key": _api_key(),
                "X-Goog-FieldMask": "id,displayName,rating,userRatingCount,reviews",
            },
            timeout=TIMEOUT,
        )
    if response.status_code != 200:
        raise PlacesError(f"Place Details failed ({response.status_code}): {response.text[:300]}")
    return response.json()


def _is_recent_and_low(item: dict, as_of: datetime) -> bool:
    if not item.get("publishTime") or item.get("rating") is None:
        return False
    published = datetime.fromisoformat(item["publishTime"])
    return item["rating"] <= MAX_RATING and as_of - WINDOW <= published <= as_of + timedelta(days=1)


def _to_review(review_id: str, item: dict) -> Review:
    return Review(
        id=review_id,
        rating=item["rating"],
        text=(item.get("text") or item.get("originalText") or {}).get("text", ""),
        publish_time=datetime.fromisoformat(item["publishTime"]),
        author=(item.get("authorAttribution") or {}).get("displayName", "Google user"),
    )


def filter_reviews(details: dict, as_of: datetime) -> tuple[list[Review], int]:
    """Keeps reviews published in the 90 days before `as_of` with rating <= 3. Done in code, not by the LLM."""
    raw = details.get("reviews") or []
    kept = [item for item in raw if _is_recent_and_low(item, as_of)]
    return [_to_review(f"R{number}", item) for number, item in enumerate(kept, 1)], len(raw)


def sample_text(kept: int, total: int) -> str:
    text = f"{kept} of {total} returned reviews in last 90 days (rating <= {MAX_RATING})"
    if kept == 0:
        text += "; no recent negative reviews were found"
    return text


def _reviews_and_sample(details: dict, as_of: datetime) -> tuple[list[Review], str]:
    reviews, total = filter_reviews(details, as_of)
    return reviews, sample_text(len(reviews), total)


def _fresh_cache(cache_file: Path, now: datetime) -> dict | None:
    """The cached Places response if it is less than 24 hours old."""
    if not cache_file.exists():
        return None
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    return cached if now - datetime.fromisoformat(cached["fetched_at"]) < CACHE_TTL else None


def _load_fixture(location_id: str) -> dict | None:
    if not FIXTURE_PATH.exists():
        return None
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8")).get(location_id)


def _from_fixture(location: Location, error: Exception) -> ReviewsResult:
    """Fallback when the API fails: the saved snapshot, filtered relative to when it was captured."""
    fixture = _load_fixture(location.location_id)
    if fixture is None:
        return [], f"Reviews could not be loaded ({error}); none are shown", "unavailable"
    fetched_at = datetime.fromisoformat(fixture["fetched_at"])
    reviews, sample = _reviews_and_sample(fixture["response"], fetched_at)
    return reviews, f"{sample} (demo data captured {fetched_at.date().isoformat()})", "demo_fixture"


def get_negative_reviews(tenant: TenantConfig, location: Location, metrics: Metrics) -> ReviewsResult:
    """Returns (reviews, sample-size text, source). Source is live / cache / demo_fixture / unavailable."""
    cache_file = _cache_dir(tenant.tenant_id, location.location_id) / "reviews.json"
    now = datetime.now(timezone.utc)

    if cached := _fresh_cache(cache_file, now):
        with metrics.track("places", "place_details", cache_hit=True):
            reviews, total = filter_reviews(cached["response"], datetime.fromisoformat(cached["fetched_at"]))
        return reviews, sample_text(len(reviews), total), "cache"

    try:
        place_id = resolve_place_id(tenant, location, metrics)
        details = fetch_place_details(place_id, metrics)
    except (PlacesError, httpx.HTTPError) as exc:
        return _from_fixture(location, exc)
    cache_file.write_text(
        json.dumps({"fetched_at": now.isoformat(), "place_id": place_id, "response": details}, indent=2),
        encoding="utf-8",
    )
    reviews, sample = _reviews_and_sample(details, now)
    return reviews, sample, "live"
