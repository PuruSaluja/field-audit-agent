"""Google Places API (New): resolve place, fetch reviews, keep the last 90 days in code, cache per location.

Google returns at most 5 reviews per place, sorted by relevance, with no newest-first option. Every review from
the last 90 days is kept, whatever its rating; which ones are negative is decided after the finalize call (the
model flags complaints at any rating, and code always counts 3 stars or lower; see core/validate.py).

Reviews are optional context, so this module never breaks an audit: any failure falls back to the saved
snapshot, or to no reviews, and the error is recorded in the run's metrics (and so in the audit log).
"""

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from field_audit.core.schemas import Location, Review, ReviewsSource, TenantConfig
from field_audit.metrics import Metrics, error_text
from field_audit.settings import CACHE_DIR, FIXTURES_DIR

FIXTURE_PATH = FIXTURES_DIR / "cached_reviews.json"
PLACES_BASE = "https://places.googleapis.com/v1"
CACHE_TTL = timedelta(hours=24)
WINDOW = timedelta(days=90)
MAX_REVIEWS = 5     # Places API (New): "A maximum of 5 reviews can be returned", "sorted by relevance"
TIMEOUT = 15.0
LIMIT_NOTE = f"Google returns at most {MAX_REVIEWS} reviews per place, chosen by relevance, not date."
UNAVAILABLE = "Customer reviews could not be loaded for this report."   # the technical error goes to the metrics

SOURCE_LABELS: dict[str, str] = {
    "live": "Live Google reviews",
    "cache": "Google reviews (cached within the last 24 hours)",
    "demo_fixture": "Demo data: a saved snapshot of Google reviews, not fetched live",
    "unavailable": "No reviews available",
}

ReviewsResult = tuple[list[Review], str, ReviewsSource]   # (recent reviews, sample sentence, source)


class PlacesError(RuntimeError):
    pass


def _cache_dir(tenant_id: str, location_id: str) -> Path:
    path = CACHE_DIR / tenant_id / location_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_json(path: Path) -> dict | None:
    """The file's JSON object, or None if the file is missing or unreadable (a broken cache counts as no cache)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: Path, data: dict) -> None:
    """Writes a temp file, then swaps it in, so a reader never sees a half-written file.
    Best effort: the cache only saves time, so a failed write is ignored."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        tmp.unlink(missing_ok=True)


def _api_key() -> str:
    key = os.getenv("GOOGLE_PLACES_API_KEY")
    if not key:
        raise PlacesError("GOOGLE_PLACES_API_KEY is not set")
    return key


def _check_status(response: httpx.Response, request: str) -> None:
    if response.status_code != 200:
        raise PlacesError(f"{request} failed ({response.status_code}): {response.text[:300]}")


def resolve_place_id(tenant: TenantConfig, location: Location, metrics: Metrics) -> str:
    """Text Search once, then reuse the saved place_id from the location cache."""
    if location.place_id:
        return location.place_id
    place_file = _cache_dir(tenant.tenant_id, location.location_id) / "place.json"
    if saved := (_read_json(place_file) or {}).get("place_id"):
        return saved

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
        _check_status(response, "Text Search")
        places = response.json().get("places", [])
        if not places:
            raise PlacesError(f"No Google listing found for {query!r}")
    place = places[0]
    _write_json(place_file, {
        "place_id": place["id"],
        "display_name": place.get("displayName", {}).get("text"),
        "formatted_address": place.get("formattedAddress"),
        "resolved_at": datetime.now(timezone.utc).isoformat(),
    })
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
        _check_status(response, "Place Details")
        return response.json()


def _is_recent(item: dict, as_of: datetime) -> bool:
    if not item.get("publishTime") or item.get("rating") is None:
        return False
    published = datetime.fromisoformat(item["publishTime"])
    return as_of - WINDOW <= published <= as_of + timedelta(days=1)


def _to_review(review_id: str, item: dict) -> Review:
    return Review(
        id=review_id,
        rating=item["rating"],
        text=(item.get("text") or item.get("originalText") or {}).get("text", ""),
        publish_time=datetime.fromisoformat(item["publishTime"]),
        author=(item.get("authorAttribution") or {}).get("displayName", "Google user"),
    )


def filter_reviews(details: dict, as_of: datetime) -> tuple[list[Review], int]:
    """Keeps reviews published in the 90 days before `as_of`, at any rating. Done in code, not by the LLM.
    Returns (recent reviews, number of reviews Google returned)."""
    raw = details.get("reviews") or []
    kept = [item for item in raw if _is_recent(item, as_of)]
    return [_to_review(f"R{number}", item) for number, item in enumerate(kept, 1)], len(raw)


def sample_text(recent: int, returned: int) -> str:
    """The honest sample sentence: Google's limit, and how many of the returned reviews are recent.
    How many contain negative feedback is added when it is shown (report.review_summary)."""
    if returned == 0:
        return "Google returned no reviews for this listing."
    if recent == 0:
        return f"{LIMIT_NOTE} None of the {returned} returned is from the last 90 days."
    verb = "is" if recent == 1 else "are"
    return f"{LIMIT_NOTE} {recent} of the {returned} returned {verb} from the last 90 days."


def _fresh_cache(cache_file: Path, now: datetime) -> dict | None:
    """The cached Places response if it is readable and less than 24 hours old."""
    cached = _read_json(cache_file)
    if cached is None:
        return None
    try:
        fetched_at = datetime.fromisoformat(cached["fetched_at"])
    except (KeyError, TypeError, ValueError):     # written in another shape: treat as no cache
        return None
    return cached if now - fetched_at < CACHE_TTL else None


def _from_fixture(location: Location) -> ReviewsResult:
    """Fallback when the API fails: the saved snapshot, filtered relative to when it was captured."""
    try:
        fixture = _read_json(FIXTURE_PATH)[location.location_id]
        fetched_at = datetime.fromisoformat(fixture["fetched_at"])
        reviews, total = filter_reviews(fixture["response"], fetched_at)
    except (KeyError, TypeError, ValueError, AttributeError):    # no snapshot for this location, or a broken one
        return [], UNAVAILABLE, "unavailable"
    sample = f"Saved snapshot from {fetched_at.date().isoformat()}. {sample_text(len(reviews), total)}"
    return reviews, sample, "demo_fixture"


def _fetch(tenant: TenantConfig, location: Location, metrics: Metrics) -> ReviewsResult:
    """The 24-hour cache if fresh, else a live call (cached only if it could be read). Raises on failure."""
    cache_file = _cache_dir(tenant.tenant_id, location.location_id) / "reviews.json"
    now = datetime.now(timezone.utc)

    if cached := _fresh_cache(cache_file, now):
        with metrics.track("places", "place_details", cache_hit=True):
            reviews, total = filter_reviews(cached["response"], datetime.fromisoformat(cached["fetched_at"]))
        return reviews, sample_text(len(reviews), total), "cache"

    place_id = resolve_place_id(tenant, location, metrics)
    details = fetch_place_details(place_id, metrics)
    reviews, total = filter_reviews(details, now)
    _write_json(cache_file, {"fetched_at": now.isoformat(), "place_id": place_id, "response": details})
    return reviews, sample_text(len(reviews), total), "live"


def get_recent_reviews(tenant: TenantConfig, location: Location, metrics: Metrics) -> ReviewsResult:
    """Returns (recent reviews, sample sentence, source). Source is live / cache / demo_fixture / unavailable.
    Never raises: on any failure it falls back to the saved snapshot, else to no reviews."""
    try:
        return _fetch(tenant, location, metrics)
    except Exception as exc:    # reviews are optional context: a failure here must never break the audit
        result = _from_fixture(location)
        metrics.record("reviews", "fallback", error=error_text(exc), source=result[2])
        return result
