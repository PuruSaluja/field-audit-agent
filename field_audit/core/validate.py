"""Deterministic checks on LLM output (plain code, no LLM).

- Every evidence id and review id must exist in this run.
- A finding needs more than checklist items: a checklist "issue" alone is not evidence of what the problem is.
- rule_id must exist in THIS tenant's standards; severity must be one of the rule's levels.
- deadline_days comes from the rule for the chosen severity (the brand standard sets deadlines).
- Tier is set here, never by the LLM, and is computed without looking at review_ids:
    customer_signal = no consultant evidence (review-only)
    confirmed       = consultant evidence + ai_can_decide + severity not high + no open question on that evidence
    needs_judgment  = everything else
- Review-only items are capped at "low" severity: reviews can never raise severity.
- Negative reviews: the ones the model flags (a complaint at any rating) plus every review rated 3 stars or lower.
  Findings may cite only negative reviews, and review themes and gaps need at least one.
Invalid findings are rejected with a reason and kept for the audit log.
"""

from field_audit.core.ingest import answer_for
from field_audit.core.schemas import (AnalyzeResult, AuditRun, Evidence, FinalizeResult, Finding, Observation, Question,
                                      Review, Rule, Severity, TenantConfig, Tier)
from field_audit.core.tenants import get_rule

LOW_RATING = 3      # a review rated this or lower always counts as negative, whatever the model says


def assign_tier(finding: Finding, rule: Rule, open_evidence_ids: set[str]) -> Tier:
    if not finding.evidence_ids:
        return "customer_signal"
    if rule.ai_can_decide and finding.severity != "high" and not (set(finding.evidence_ids) & open_evidence_ids):
        return "confirmed"
    return "needs_judgment"


def split_signals(findings: list[Finding]) -> tuple[list[Finding], list[Finding]]:
    """(audit findings, customer signals). Customer signals are review-only and never part of the action plan."""
    audit = [f for f in findings if f.tier != "customer_signal"]
    signals = [f for f in findings if f.tier == "customer_signal"]
    return audit, signals


def negative_reviews(run: AuditRun) -> list[Review]:
    """The reviews shown to people (app and report): those accepted as negative. The audit log keeps them all."""
    ids = set(run.result.negative_review_ids) if run.result else set()
    return [r for r in run.reviews if r.id in ids]


def unanswered_evidence_ids(questions: list[Question], answers: dict[str, str]) -> set[str]:
    """Evidence items whose clarifying question the consultant left unanswered (still vague)."""
    return {q.evidence_id for q in questions if not answer_for(answers, q.id)}


def _unknown_ids(ids: list[str], known: set[str]) -> list[str]:
    return [i for i in ids if i not in known]


def _rejection_reasons(finding: Finding, rule: Rule | None, tenant: TenantConfig,
                       evidence_ids: set[str], checklist_ids: set[str], review_ids: set[str]) -> list[str]:
    """Why a finding must be rejected; an empty list means it is valid."""
    reasons = []
    if bad := _unknown_ids(finding.evidence_ids, evidence_ids):
        reasons.append(f"unknown evidence id(s): {', '.join(bad)}")
    if finding.evidence_ids and set(finding.evidence_ids) <= checklist_ids:
        reasons.append("cites only checklist items; a checklist issue alone is not evidence")
    if bad := _unknown_ids(finding.review_ids, review_ids):
        reasons.append(f"unknown review id(s): {', '.join(bad)}")
    if not finding.evidence_ids and not finding.review_ids:
        reasons.append("no evidence or review cited")
    if rule is None:
        reasons.append(f"rule_id {finding.rule_id!r} is not in {tenant.tenant_id}'s standards")
    elif finding.severity not in rule.severity:
        reasons.append(f"severity {finding.severity!r} is not a level of rule {finding.rule_id}")
    return reasons


def _apply_rule(finding: Finding, rule: Rule, open_evidence_ids: set[str]) -> Finding:
    """Deadline and tier always come from the brand rule, never from the model."""
    finding.deadline_days = rule.deadline_days[finding.severity]
    finding.tier = assign_tier(finding, rule, open_evidence_ids)
    return finding


def _normalize(finding: Finding, rule: Rule, open_evidence_ids: set[str]) -> Finding:
    """A valid finding as the consultant first sees it."""
    updated = finding.model_copy(deep=True)
    if not updated.evidence_ids:
        updated.severity = "low"            # review-only: reviews can never raise severity
    updated.status = "pending"
    return _apply_rule(updated, rule, open_evidence_ids)


def validate_findings(
    findings: list[Finding],
    *,
    tenant: TenantConfig,
    evidence: list[Evidence],
    reviews: list[Review],
    stage: str,
    open_evidence_ids: set[str],
) -> tuple[list[Finding], list[dict]]:
    """Returns (valid findings, rejections)."""
    evidence_ids = {e.id for e in evidence}
    checklist_ids = {e.id for e in evidence if e.source == "checklist"}
    review_ids = {r.id for r in reviews}
    valid: list[Finding] = []
    rejections: list[dict] = []
    for finding in findings:
        rule = get_rule(tenant, finding.rule_id)
        reasons = _rejection_reasons(finding, rule, tenant, evidence_ids, checklist_ids, review_ids)
        if rule is None or reasons:     # an unknown rule always has a reason; checking it also narrows the type
            rejections.append({"stage": stage, "finding_id": finding.id, "rule_id": finding.rule_id,
                               "reason": "; ".join(reasons), "finding": finding.model_dump()})
        else:
            valid.append(_normalize(finding, rule, open_evidence_ids))
    return valid, rejections


def validate_questions(questions: list[Question], evidence: list[Evidence], stage: str) -> tuple[list[Question], list[dict]]:
    evidence_ids = {e.id for e in evidence}
    valid = [q for q in questions if q.evidence_id in evidence_ids]
    rejections = [{"stage": stage, "question_id": q.id, "reason": f"unknown evidence id: {q.evidence_id}",
                   "question": q.model_dump()} for q in questions if q.evidence_id not in evidence_ids]
    return valid, rejections


def validate_observations(observations: list[Observation], evidence: list[Evidence],
                          stage: str) -> tuple[list[Observation], list[dict]]:
    evidence_ids = {e.id for e in evidence}
    valid: list[Observation] = []
    rejections: list[dict] = []
    for observation in observations:
        bad = _unknown_ids(observation.evidence_ids, evidence_ids)
        if bad or not observation.evidence_ids:
            rejections.append({"stage": stage, "reason": f"unknown or missing evidence id(s): {', '.join(bad) or 'none'}",
                               "observation": observation.model_dump()})
        else:
            valid.append(observation)
    return valid, rejections


def validate_analyze(result: AnalyzeResult, *, tenant: TenantConfig, evidence: list[Evidence],
                     reviews: list[Review]) -> tuple[AnalyzeResult, list[dict]]:
    questions, question_rejections = validate_questions(result.questions, evidence, "analyze")
    open_ids = {q.evidence_id for q in questions}    # every question is still open during the first pass
    findings, finding_rejections = validate_findings(result.draft_findings, tenant=tenant, evidence=evidence,
                                                     reviews=reviews, stage="analyze", open_evidence_ids=open_ids)
    observations, observation_rejections = validate_observations(result.observations, evidence, "analyze")
    validated = AnalyzeResult(questions=questions, draft_findings=findings, observations=observations)
    return validated, question_rejections + finding_rejections + observation_rejections


def negative_review_ids(flagged: list[str], reviews: list[Review]) -> tuple[list[str], list[dict]]:
    """The model's flags (complaints at any rating) plus every review rated LOW_RATING or lower. Unknown ids are
    dropped and logged."""
    known = {r.id for r in reviews}
    rejections = [{"stage": "finalize", "review_id": rid, "reason": f"unknown review id flagged as negative: {rid}"}
                  for rid in flagged if rid not in known]
    return [r.id for r in reviews if r.id in flagged or r.rating <= LOW_RATING], rejections


def _drop_non_negative_reviews(findings: list[Finding], reviews: list[Review],
                               negative: list[str]) -> tuple[list[Finding], list[dict]]:
    """Findings may cite only negative reviews: a real review without negative feedback is removed from the finding
    (and logged). Unknown ids are left in place, so validate_findings rejects the finding."""
    non_negative = {r.id for r in reviews} - set(negative)
    rejections = [{"stage": "finalize", "finding_id": f.id,
                   "reason": f"review(s) without negative feedback removed from the finding: {', '.join(removed)}"}
                  for f in findings if (removed := [rid for rid in f.review_ids if rid in non_negative])]
    cleaned = [f.model_copy(update={"review_ids": [rid for rid in f.review_ids if rid not in non_negative]})
               for f in findings]
    return cleaned, rejections


def _review_context(result: FinalizeResult, negative: list[str]) -> tuple[list[str], list[str], list[dict]]:
    """Review themes and gaps need at least one negative review; otherwise they are dropped (and logged)."""
    if negative or not (result.review_themes or result.gaps):
        return result.review_themes, result.gaps, []
    rejection = {"stage": "finalize", "subject": "review themes and gaps",
                 "reason": "no negative reviews to base them on", "dropped": result.review_themes + result.gaps}
    return [], [], [rejection]


def validate_finalize(result: FinalizeResult, *, tenant: TenantConfig, evidence: list[Evidence], reviews: list[Review],
                      questions: list[Question], answers: dict[str, str]) -> tuple[FinalizeResult, list[dict]]:
    open_ids = unanswered_evidence_ids(questions, answers)
    negative, negative_rejections = negative_review_ids(result.negative_review_ids, reviews)
    cited, review_rejections = _drop_non_negative_reviews(result.findings, reviews, negative)
    findings, finding_rejections = validate_findings(cited, tenant=tenant, evidence=evidence,
                                                     reviews=reviews, stage="finalize", open_evidence_ids=open_ids)
    observations, observation_rejections = validate_observations(result.observations, evidence, "finalize")
    themes, gaps, context_rejections = _review_context(result, negative)
    validated = FinalizeResult(findings=findings, observations=observations, review_themes=themes, gaps=gaps,
                               negative_review_ids=negative)
    rejections = negative_rejections + review_rejections + finding_rejections + observation_rejections
    return validated, rejections + context_rejections


def apply_severity_edit(finding: Finding, new_severity: Severity, tenant: TenantConfig,
                        open_evidence_ids: set[str]) -> Finding:
    """Consultant changed severity: recompute deadline and tier from the rule."""
    rule = get_rule(tenant, finding.rule_id)
    updated = finding.model_copy(deep=True)
    updated.severity = new_severity
    return _apply_rule(updated, rule, open_evidence_ids) if rule else updated
