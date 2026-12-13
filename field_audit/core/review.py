"""Consultant decisions on findings: approve, reject, edit. Every change is recorded on the run (the audit trail)."""

from datetime import datetime, timezone

from field_audit.core.schemas import AuditRun, Severity, TenantConfig
from field_audit.core.validate import apply_severity_edit, unanswered_evidence_ids

EDITABLE_FIELDS = ("franchisee_text", "corrective_action", "severity", "deadline_days", "tier")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record(run: AuditRun, finding_id: str, **fields) -> dict:
    """One audit-trail entry: which finding, what happened, who did it, and when."""
    return {"finding_id": finding_id, **fields, "by": run.consultant, "at": now_iso()}


def decide_finding(run: AuditRun, finding_id: str, decision: str) -> None:
    """Approve or reject a finding. Repeating the current decision (a double tap) records nothing."""
    if any(f.id == finding_id and f.status == decision for f in run.result.findings):
        return
    run.result.findings = [f.model_copy(update={"status": decision}) if f.id == finding_id else f
                           for f in run.result.findings]
    run.approvals.append(_record(run, finding_id, decision=decision))


def _item_text(item) -> str:
    return item if isinstance(item, str) else item.text   # themes and gaps are strings; observations carry .text


def remove_context_item(run: AuditRun, kind: str, text: str) -> None:
    """Remove an observation, review theme or gap from the report; the removed text stays in the audit trail.
    Matched by text, not position, so a repeated tap removes nothing more."""
    items = getattr(run.result, kind)
    kept = [item for item in items if _item_text(item) != text]
    if len(kept) == len(items):
        return
    setattr(run.result, kind, kept)
    run.approvals.append({"item": kind, "decision": "removed", "text": text, "by": run.consultant, "at": now_iso()})


def edit_finding(run: AuditRun, finding_id: str, *, text: str, action: str, severity: Severity | None,
                 tenant: TenantConfig) -> None:
    """Apply a consultant edit. A severity change re-derives the deadline and tier from the brand rule."""
    findings = run.result.findings
    index = next(i for i, f in enumerate(findings) if f.id == finding_id)
    before = findings[index]
    after = before.model_copy(update={"franchisee_text": text.strip(), "corrective_action": action.strip()})
    new_severity = severity or before.severity
    if new_severity != before.severity:
        open_ids = unanswered_evidence_ids(run.analyze_result.questions, run.answers)
        after = apply_severity_edit(after, new_severity, tenant, open_ids)
    after.status = "edited"
    run.edits += [_record(run, finding_id, field=field, before=getattr(before, field), after=getattr(after, field))
                  for field in EDITABLE_FIELDS if getattr(before, field) != getattr(after, field)]
    findings[index] = after
    run.approvals.append(_record(run, finding_id, decision="edited"))
