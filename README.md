# Field Audit Intelligence (POC)

An AI assistant that helps field consultants turn on-site observations into standardized, evidence-backed audit reports for franchisees. Recent negative Google reviews (low-rated, or any review with a complaint) are added as customer context only. No finding reaches the franchisee without evidence and a consultant's approval.

Example location: Wolf Creek Golf Club, 3000 Union Rd SW, Atlanta, GA 30331.

- **Live app:** https://field-audit-agent-besk64ztjga9fcf3nwijff.streamlit.app/ (click **Load sample notes** to try a Wolf Creek visit)
- **Source code:** https://github.com/PuruSaluja/field-audit-agent

## Setup

Requires Python 3.14 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync          # installs the dependencies and the field_audit package
```

Copy `.env.example` to `.env` and fill in your keys (`.env` is gitignored):

```bash
cp .env.example .env
```

## Run

```bash
uv run streamlit run app.py       # the app (mobile-first)
uv run evals/eval.py              # mini eval: 12 cases x 3 runs (about $0.33)
uv run evals/eval.py --runs 1 --case vague_floor   # one case
```

In the app, **Load sample notes** fills in a Wolf Creek visit. The flow is: setup, capture, clarifying questions, review (approve, edit, or reject each finding), then export to PDF or DOCX.

## How it works

```
consultant input -> evidence list (E1, E2, ...)
                 -> [parallel] Google reviews: Places API -> keep the last 90 days, any rating (code) -> 24 h cache
                 -> LLM call 1, analyze: questions / draft findings / observations
                 -> consultant answers the questions (answers become new evidence)
                 -> LLM call 2, finalize: findings, actions, deadlines, negative reviews, review themes, gaps
                 -> validation in code: ids, rules, severities, deadlines, tiers; <= 3 stars always counts as negative
                 -> consultant approves / edits / rejects each finding, and can remove observations, themes, gaps
                 -> franchisee PDF (+ DOCX) and a JSON audit log per run
```

- **Two LLM calls, not an open-ended agent.** The model only clarifies, classifies, and writes. Fetching and filtering reviews, assigning tiers, and validation are plain code.
- **Tiers are set by code** (`field_audit/core/validate.py`), not by the model:
  - `customer_signal`: review-only, with no consultant evidence.
  - `confirmed`: consultant evidence, a rule with `ai_can_decide: true`, severity below high, and no unanswered question on that evidence.
  - `needs_judgment`: everything else.

  Reviews can never raise severity or change the tier.
- **Brand standards are config.** Each brand (tenant) is one YAML file in `config/tenants/<tenant_id>/standards.yaml`, with rules, severity levels, deadlines, and `ai_can_decide`. The agent loads one tenant per audit. Logs and caches are stored per tenant and location.
- **Structured output.** Both calls use the API's JSON-schema output format, built from the Pydantic models in `field_audit/core/schemas.py`. Output is parsed with Pydantic and retried once on a validation error. Forced tool use is not used, because `claude-sonnet-5-5` rejects a forced `tool_choice`. Server-side refusal fallback is enabled.
- **Prompt caching.** The system rules and the brand standards come first in every request and are marked for caching.

## Project layout

```
app.py                      Streamlit UI: the file you run (UI only, no audit logic)
field_audit/                all application code (an installed Python package)
  settings.py               every folder path and the model name, defined once
  metrics.py                tokens, cost and latency per call
  agent/                    everything AI
    llm.py                  the two LLM calls: analyze() and finalize()
    prompts/                system.md, analyze.md, finalize.md (versioned; version + hash recorded per run)
  core/                     audit rules: no AI, no UI
    schemas.py              data models
    tenants.py              loads one brand's standards
    ingest.py               consultant input -> evidence list (E1, E2, ...)
    validate.py             id and rule checks, deadlines, tiers
    review.py               approve / edit / reject / remove, recorded in the audit trail
  reviews/
    google_places.py        Google Places client, 90-day filter (any rating), cache, demo fallback
  reporting/
    report.py               franchisee report (PDF and DOCX share one set of wording)
    audit_log.py            logs/{tenant}/{location}/{run_id}.json
config/tenants/             brand standards: one standards.yaml per brand
fixtures/                   sample Wolf Creek notes (the saved Google reviews snapshot is kept local only)
evals/                      cases.json and eval.py
docs/                       WRITEUP.md (2-page write-up) and DEV_LOG.md (how AI tools were used, and the human decisions)
logs/, cache/               created at run time (gitignored)
```

## Notes

- **Reviews.** Google's Places API returns at most 5 reviews per place, chosen by relevance, not date. Code keeps the ones from the last 90 days at any rating; the finalize call flags which ones contain a complaint, and code always counts 3 stars or lower as negative. Only negative reviews are shown, and the report says how many reviews were returned, how many are recent, and how many are negative. In a December 2026 run, 4 of the 5 returned reviews were recent; the two 4-star ones complain (no food or cold beer at the turn, warm drinks): "never have any food at the turn" supports the snack-bar finding, and warm drinks and tee markers become topics to check. Reviews are cached for 24 hours per location. If the API call fails, the app falls back to a saved snapshot of a live response (`fixtures/cached_reviews.json`), labeled "demo data". That file holds real reviews and reviewer names, so it is gitignored and not in this repo; without it, the report says only that customer reviews could not be loaded, and the technical error goes to the audit log. The eval also covers review linking, gaps, and customer signals with clearly synthetic test reviews.
- **Deploy.** Use Streamlit Community Cloud with Python 3.14 and the keys added as secrets. Otherwise, use the `Dockerfile`, passing the keys as environment variables at runtime. `.dockerignore` keeps `.env` out of the image.
