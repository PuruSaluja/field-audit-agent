"""Pydantic models shared by every module (the shape of all audit data).

Tenant isolation: every run (AuditRun) carries tenant_id and location_id, and runs are
stored under logs/{tenant_id}/{location_id}/. Evidence, reviews and findings live inside a run.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["low", "medium", "high"]
Tier = Literal["confirmed", "needs_judgment", "customer_signal"]
ReviewsSource = Literal["live", "cache", "demo_fixture", "unavailable"]


# ---------- Tenant (brand) configuration ----------

class Rule(BaseModel):
    rule_id: str
    standard: str
    severity: dict[str, str]          # level -> description (low / medium / high)
    deadline_days: dict[str, int]     # level -> days to fix
    ai_can_decide: bool


class Category(BaseModel):
    id: str
    name: str
    rules: list[Rule]


class Location(BaseModel):
    location_id: str
    name: str
    address: str
    timezone: str                # IANA name, e.g. "America/New_York": the visit date and deadlines use local time
    place_id: str | None = None


class TenantConfig(BaseModel):
    tenant_id: str
    brand_name: str
    version: str
    locations: list[Location]
    categories: list[Category]


# ---------- Audit data ----------

class Evidence(BaseModel):
    id: str                      # "E1"
    source: Literal["checklist", "note", "photo_description", "consultant_answer"]
    category_id: str | None = None
    text: str


class Review(BaseModel):
    id: str                      # "R1"
    rating: int
    text: str
    publish_time: datetime
    author: str


class Question(BaseModel):
    id: str                      # "Q1"
    evidence_id: str
    text: str


class Observation(BaseModel):
    evidence_ids: list[str]
    text: str                    # noted, not a violation


class Finding(BaseModel):
    id: str                      # "F1"
    rule_id: str
    evidence_ids: list[str]
    review_ids: list[str] = Field(default_factory=list, description="Supporting customer context only (R# ids).")
    severity: Severity
    tier: Tier | None = Field(default=None, description="Leave null. Set by code, never by the model.")
    consultant_notes: str        # internal reasoning, never shown to franchisee
    franchisee_text: str         # plain-language finding
    corrective_action: str
    deadline_days: int | None = Field(default=None, description="The rule's deadline_days for the chosen severity.")
    status: Literal["pending", "approved", "edited", "rejected"] = Field(
        default="pending", description="Leave as pending. Set by the consultant."
    )


class AnalyzeResult(BaseModel):
    questions: list[Question]
    draft_findings: list[Finding]
    observations: list[Observation]


class FinalizeResult(BaseModel):
    findings: list[Finding]
    observations: list[Observation]
    review_themes: list[str]
    gaps: list[str]              # customers mention it, audit didn't cover it
    negative_review_ids: list[str] = Field(
        description="Ids of reviews that contain a complaint or negative feedback, at any star rating."
    )


class AuditRun(BaseModel):
    run_id: str
    tenant_id: str
    location_id: str
    consultant: str
    created_at: datetime
    inputs: dict = Field(default_factory=dict)          # raw checklist / notes / photo descriptions
    evidence: list[Evidence] = Field(default_factory=list)
    reviews: list[Review] = Field(default_factory=list)  # every review from the last 90 days, any rating
    review_sample: str = ""      # "Google returns at most 5 reviews ... 2 of the 5 returned are from the last 90 days."
    reviews_source: ReviewsSource = "unavailable"
    analyze_result: AnalyzeResult | None = None
    answers: dict[str, str] = Field(default_factory=dict)  # question id -> consultant answer
    result: FinalizeResult | None = None
    rejections: list[dict] = Field(default_factory=list)   # findings rejected by validation, with reasons
    model: str = ""
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    standards_version: str = ""  # the brand rulebook used, e.g. "1.0+3fa2c1d0" (declared version + file hash)
    raw_outputs: list[dict] = Field(default_factory=list)  # raw LLM text per call
    metrics: list[dict] = Field(default_factory=list)
    edits: list[dict] = Field(default_factory=list)        # before/after per consultant change
    approvals: list[dict] = Field(default_factory=list)    # approve / edit / reject decisions with timestamps
    approved_at: datetime | None = None
