"""Franchisee report: PDF (default) and DOCX (optional), built from the same data.

Only consultant-approved or -edited findings appear. consultant_notes never appear.
Review-only (customer_signal) items appear under customer context, never in the action plan.
Only reviews accepted as negative are listed; the sample sentence says how few reviews Google returns.
The evidence appendix lists only evidence behind what the report contains (approved findings, kept observations).
Dates use the location's local time zone.

report_data() decides WHAT the franchisee sees; the *_line() helpers decide the wording (shared by
both formats); build_pdf() and build_docx() only add each format's layout.
"""

import io
from datetime import date, timedelta
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from docx import Document
from docx.shared import Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer

from field_audit.core.schemas import AuditRun, Finding, FinalizeResult, TenantConfig
from field_audit.core.tenants import category_name, find_rule, get_location
from field_audit.core.validate import negative_reviews, split_signals
from field_audit.reviews.google_places import SOURCE_LABELS

SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
APPROVED = ("approved", "edited")
NO_FINDINGS = "No findings require corrective action."
NONE_RECORDED = "None recorded."

_STYLES = getSampleStyleSheet()
_BODY = _STYLES["BodyText"]
_SMALL = ParagraphStyle("small", parent=_BODY, fontSize=8.5, textColor=colors.HexColor("#444444"))
_H1, _H2, _H3 = _STYLES["Title"], _STYLES["Heading2"], _STYLES["Heading3"]


# ---------- What the franchisee sees ----------

def days_label(n: int | None) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def source_label(source: str) -> str:
    """Evidence source as shown to people, e.g. "photo_description" -> "photo description"."""
    return source.replace("_", " ")


def _finding_item(finding: Finding, tenant: TenantConfig, visit_date: date) -> dict:
    category, rule = find_rule(tenant, finding.rule_id) or (None, None)
    return {
        "id": finding.id,
        "category": category.name if category else "",
        "rule_id": finding.rule_id,
        "standard": rule.standard if rule else "",
        "severity": finding.severity,
        "finding": finding.franchisee_text,
        "action": finding.corrective_action,
        "deadline_days": finding.deadline_days,
        "deadline_date": (visit_date + timedelta(days=finding.deadline_days or 0)).isoformat(),
        "evidence_ids": finding.evidence_ids,
    }


def review_summary(run: AuditRun) -> str:
    """The sample sentence as shown in the app and the report, with how many recent reviews are negative."""
    if run.reviews_source == "unavailable" or not run.reviews:
        return run.review_sample
    count = len(negative_reviews(run))
    if count == 0:
        return f"{run.review_sample} None of them contains negative feedback."
    return f"{run.review_sample} {count} of them {'contains' if count == 1 else 'contain'} negative feedback."


def _review_disclaimer(run: AuditRun) -> str:
    """When reviews could not be loaded, only the neutral sentence: technical errors never reach the franchisee."""
    if run.reviews_source == "unavailable":
        return review_summary(run)
    return f"{review_summary(run)} Customer context, not audit findings."


def report_data(run: AuditRun, tenant: TenantConfig) -> dict:
    """Everything the franchisee sees, in report order."""
    location = get_location(tenant, run.location_id)
    visit_date = run.created_at.astimezone(ZoneInfo(location.timezone)).date()
    result = run.result or FinalizeResult(findings=[], observations=[], review_themes=[], gaps=[],
                                          negative_review_ids=[])
    audit, signals = split_signals([f for f in result.findings if f.status in APPROVED])
    audit.sort(key=lambda f: (SEVERITY_RANK[f.severity], f.deadline_days or 0))
    findings = [_finding_item(f, tenant, visit_date) for f in audit]
    cited = {eid for item in [*audit, *result.observations] for eid in item.evidence_ids}
    return {
        "brand": tenant.brand_name,
        "location_name": location.name,
        "address": location.address,
        "visit_date": visit_date.isoformat(),
        "consultant": run.consultant,
        "run_id": run.run_id,
        "standards_version": run.standards_version,
        "counts": {level: sum(1 for f in audit if f.severity == level) for level in ("high", "medium", "low")},
        "priorities": findings[:3],
        "findings": findings,
        "observations": [o.text for o in result.observations],
        "customer_context": {
            "disclaimer": _review_disclaimer(run),
            "source_label": SOURCE_LABELS[run.reviews_source],
            "themes": result.review_themes,
            "gaps": result.gaps,
            "signals": [_finding_item(f, tenant, visit_date) for f in signals],
            "reviews": [{"id": r.id, "rating": r.rating, "date": r.publish_time.date().isoformat(),
                         "author": r.author, "text": r.text} for r in negative_reviews(run)],
        },
        "evidence": [{"id": e.id, "category": category_name(tenant, e.category_id),
                      "source": source_label(e.source), "text": e.text} for e in run.evidence if e.id in cited],
    }


# ---------- Wording shared by both formats ----------

def title_line(data: dict) -> str:
    return f"{data['brand']}: field audit report"


def location_line(data: dict) -> str:
    return data["location_name"] + (f", {data['address']}" if data["address"] else "")


def summary_line(counts: dict) -> str:
    return (f"{sum(counts.values())} finding(s) to address: {counts['high']} high, {counts['medium']} medium, "
            f"{counts['low']} low severity.")


def priority_line(item: dict) -> str:
    return f"{item['category']}: {item['finding']} (due {item['deadline_date']})"


def finding_heading(item: dict) -> str:
    return f"{item['id']}. {item['category']}: {item['severity']} severity"


def finding_fields(item: dict) -> list[tuple[str, str, bool]]:
    """(label, value, is_detail) rows for one finding; detail rows print smaller in the PDF."""
    return [
        ("Finding", item["finding"], False),
        ("Corrective action", item["action"], False),
        ("Deadline", f"{item['deadline_date']} ({days_label(item['deadline_days'])} from visit)", False),
        (f"Brand standard {item['rule_id']}", item["standard"], True),
        ("Evidence", f"{', '.join(item['evidence_ids'])} (see appendix)", True),
    ]


def signal_parts(item: dict) -> tuple[str, str]:
    return (f"Customer signal, not verified by this audit ({item['category']})",
            f"{item['finding']} Suggested check: {item['action']}")


def review_line(review: dict) -> str:
    return f"{review['id']} - {review['rating']}/5 - {review['date']} - {review['author']}: {review['text']}"


def evidence_line(evidence: dict) -> str:
    return f"{evidence['id']} [{evidence['category']}, {evidence['source']}]: {evidence['text']}"


def footer_line(data: dict) -> str:
    standards = data["standards_version"] or "not recorded"
    return (f"Prepared with AI assistance. Every finding in this report was reviewed and approved by the consultant. "
            f"Audit reference: {data['run_id']}. Brand standards version: {standards}. "
            f"To question a finding, contact your field consultant with this reference.")


# ---------- PDF ----------

def _para(text: str, style: ParagraphStyle = _BODY) -> Paragraph:
    return Paragraph(escape(str(text)), style)


def _labeled(label: str, value: str, style: ParagraphStyle = _BODY) -> Paragraph:
    return Paragraph(f"<b>{escape(label)}:</b> {escape(value)}", style)


def _pdf_header(data: dict) -> list:
    return [
        _para(title_line(data), _H1),
        _labeled("Location", location_line(data)),
        Paragraph(f"<b>Visit date:</b> {data['visit_date']} &nbsp;&nbsp; <b>Consultant:</b> "
                  f"{escape(data['consultant'])}", _BODY),
        Spacer(1, 10),
    ]


def _pdf_summary(data: dict) -> list:
    story = [_para("Summary", _H2), _para(summary_line(data["counts"]))]
    if data["priorities"]:
        story.append(_para("Top priorities:"))
        story += [_para(f"{number}. {priority_line(item)}") for number, item in enumerate(data["priorities"], 1)]
    return story


def _pdf_findings(data: dict) -> list:
    story = [Spacer(1, 6), _para("Findings and corrective action plan", _H2)]
    if not data["findings"]:
        story.append(_para(NO_FINDINGS))
    for item in data["findings"]:
        rows = [_labeled(label, value, _SMALL if detail else _BODY) for label, value, detail in finding_fields(item)]
        story.append(KeepTogether([_para(finding_heading(item), _H3), *rows, Spacer(1, 6)]))
    return story


def _pdf_observations(data: dict) -> list:
    bullets = [_para(f"- {o}") for o in data["observations"]] or [_para(NONE_RECORDED)]
    return [_para("Observations (no action needed)", _H2), *bullets]


def _pdf_customer_context(data: dict) -> list:
    cc = data["customer_context"]
    story = [Spacer(1, 6), _para("Customer context", _H2), Paragraph(f"<i>{escape(cc['disclaimer'])}</i>", _BODY),
             _para(f"Source: {cc['source_label']}", _SMALL)]
    if cc["themes"]:
        story += [_para("Themes in recent reviews:"), *[_para(f"- {t}") for t in cc["themes"]]]
    if cc["gaps"]:
        story += [_para("Topics to consider checking (mentioned by customers, not covered by this audit):"),
                  *[_para(f"- {g}") for g in cc["gaps"]]]
    story += [_labeled(*signal_parts(s)) for s in cc["signals"]]
    story += [_para(review_line(r), _SMALL) for r in cc["reviews"]]
    return story


def _pdf_appendix(data: dict) -> list:
    return [Spacer(1, 6), _para("Evidence appendix", _H2), *[_para(evidence_line(e), _SMALL) for e in data["evidence"]],
            Spacer(1, 10), _para(footer_line(data), _SMALL)]


def build_pdf(data: dict) -> bytes:
    """`data` is the dict from report_data()."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=LETTER, leftMargin=0.8 * inch, rightMargin=0.8 * inch,
                            topMargin=0.7 * inch, bottomMargin=0.7 * inch,
                            title=f"Audit report - {data['location_name']} - {data['visit_date']}")
    doc.build([*_pdf_header(data), *_pdf_summary(data), *_pdf_findings(data), *_pdf_observations(data),
               *_pdf_customer_context(data), *_pdf_appendix(data)])
    return buffer.getvalue()


# ---------- DOCX ----------

def build_docx(data: dict) -> bytes:
    """`data` is the dict from report_data()."""
    doc = Document()
    doc.styles["Normal"].font.size = Pt(10.5)
    doc.add_heading(title_line(data), 0)
    doc.add_paragraph(f"Location: {location_line(data)}")
    doc.add_paragraph(f"Visit date: {data['visit_date']}    Consultant: {data['consultant']}")

    doc.add_heading("Summary", 1)
    doc.add_paragraph(summary_line(data["counts"]))
    for item in data["priorities"]:
        doc.add_paragraph(priority_line(item), style="List Number")

    doc.add_heading("Findings and corrective action plan", 1)
    if not data["findings"]:
        doc.add_paragraph(NO_FINDINGS)
    for item in data["findings"]:
        doc.add_heading(finding_heading(item), 2)
        for label, value, _ in finding_fields(item):
            doc.add_paragraph(f"{label}: {value}")

    doc.add_heading("Observations (no action needed)", 1)
    for observation in data["observations"] or [NONE_RECORDED]:
        doc.add_paragraph(observation, style="List Bullet")

    cc = data["customer_context"]
    doc.add_heading("Customer context", 1)
    doc.add_paragraph(cc["disclaimer"]).runs[0].italic = True
    doc.add_paragraph(f"Source: {cc['source_label']}")
    for theme in cc["themes"]:
        doc.add_paragraph(theme, style="List Bullet")
    for gap in cc["gaps"]:
        doc.add_paragraph(f"To consider checking: {gap}", style="List Bullet")
    for signal in cc["signals"]:
        label, text = signal_parts(signal)
        doc.add_paragraph(f"{label}: {text}")
    for review in cc["reviews"]:
        doc.add_paragraph(review_line(review))

    doc.add_heading("Evidence appendix", 1)
    for evidence in data["evidence"]:
        doc.add_paragraph(evidence_line(evidence))
    doc.add_paragraph(footer_line(data))

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
