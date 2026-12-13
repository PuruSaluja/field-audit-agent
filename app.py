"""Field audit assistant: Streamlit UI (mobile-first, step-based).

Steps: setup -> capture -> clarify -> review -> export. Run: uv run streamlit run app.py
This file is UI only; the audit logic lives in the field_audit package.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import get_args

import streamlit as st

from field_audit.agent.llm import AgentError, analyze, finalize, prompt_versions
from field_audit.core.ingest import add_answers, build_evidence
from field_audit.core.review import decide_finding, edit_finding, remove_context_item
from field_audit.core.schemas import AnalyzeResult, AuditRun, Evidence, Finding, Location, Review, Rule, Severity, TenantConfig
from field_audit.core.tenants import (category_name, find_rule, get_location, list_tenants, load_tenant,
                                      standards_version)
from field_audit.core.validate import negative_reviews, validate_analyze, validate_finalize
from field_audit.metrics import Metrics
from field_audit.reporting.audit_log import log_path, new_run_id, write_run
from field_audit.reporting.report import build_docx, build_pdf, days_label, report_data, review_summary, source_label
from field_audit.reviews.google_places import SOURCE_LABELS, ReviewsResult, get_recent_reviews
from field_audit.settings import FIXTURES_DIR, MODEL, ROOT

SAMPLE_NOTES = FIXTURES_DIR / "wolf_creek_notes.json"
CHECKLIST_OPTIONS = ["pass", "issue", "n/a"]
TIER_ORDER = [
    ("needs_judgment", "Needs your judgment"),
    ("confirmed", "Confirmed by brand rules"),
    ("customer_signal", "Customer signals (unverified, from reviews)"),
]
SEVERITY_BADGE = {"high": ("High", "red"), "medium": ("Medium", "orange"), "low": ("Low", "blue")}
PROGRESS_EVERY = 120   # characters of streamed output between progress updates

st.set_page_config(page_title="Field audit assistant", page_icon=":material/fact_check:", layout="centered")

# ---------- State ----------
st.session_state.setdefault("step", "setup")
st.session_state.setdefault("run", None)
st.session_state.setdefault("metrics", None)
st.session_state.setdefault("editing", None)
st.session_state.setdefault("error", None)


def active() -> dict:
    """Brand, location and consultant fixed when the audit starts (setup widgets stop rendering after setup)."""
    return st.session_state.active


def tenant() -> TenantConfig:
    return load_tenant(active()["tenant_id"])


def run() -> AuditRun:
    return st.session_state.run


def save() -> None:
    run().metrics = st.session_state.metrics.records
    write_run(run())


# ---------- Callbacks ----------

def _begin(tenant_id: str, location_id: str, consultant: str) -> None:
    st.session_state.active = {"tenant_id": tenant_id, "location_id": location_id, "consultant": consultant}
    st.session_state.step = "capture"


def load_sample() -> None:
    sample = json.loads(SAMPLE_NOTES.read_text(encoding="utf-8"))
    st.session_state.tenant_id = sample["tenant_id"]
    st.session_state.location_id = sample["location_id"]
    st.session_state.consultant = sample["consultant"]
    for category in load_tenant(sample["tenant_id"]).categories:
        st.session_state[f"check_{category.id}"] = sample["checklist"].get(category.id)
        st.session_state[f"note_{category.id}"] = sample["notes"].get(category.id, "")
        st.session_state[f"photo_{category.id}"] = sample["photo_descriptions"].get(category.id, "")
    _begin(sample["tenant_id"], sample["location_id"], sample["consultant"])


def start_audit() -> None:
    consultant = st.session_state.get("consultant", "").strip()
    if not consultant:
        st.session_state.error = "Enter your name to start."
        return
    st.session_state.error = None
    _begin(st.session_state.tenant_id, st.session_state.location_id, consultant)


def go(step: str) -> None:
    st.session_state.step = step


def to_export() -> None:
    if run().approved_at is None:
        run().approved_at = datetime.now(timezone.utc)
        save()
    go("export")


def set_editing(finding_id: str | None) -> None:
    st.session_state.editing = finding_id


def decide(finding_id: str, decision: str) -> None:
    decide_finding(run(), finding_id, decision)
    save()


def remove_item(kind: str, text: str) -> None:
    remove_context_item(run(), kind, text)
    save()


def save_edit(finding_id: str) -> None:
    edit_finding(
        run(), finding_id,
        text=st.session_state[f"edit_text_{finding_id}"],
        action=st.session_state[f"edit_action_{finding_id}"],
        severity=st.session_state[f"edit_sev_{finding_id}"],
        tenant=tenant(),
    )
    set_editing(None)
    save()


def reset() -> None:
    for key in list(st.session_state.keys()):
        del st.session_state[key]


# ---------- Pipeline steps ----------

def _collect_inputs(config: TenantConfig) -> tuple[dict, dict, dict]:
    """(checklist, notes, photo descriptions), each keyed by category id, from the capture form."""
    checklist = {c.id: st.session_state.get(f"check_{c.id}") or "" for c in config.categories}
    notes = {c.id: st.session_state.get(f"note_{c.id}", "") for c in config.categories}
    photos = {c.id: st.session_state.get(f"photo_{c.id}", "") for c in config.categories}
    return checklist, notes, photos


def _progress(box):
    """Streaming callback that shows how much of the draft has arrived."""
    received = shown = 0

    def on_text(chunk: str) -> None:
        nonlocal received, shown
        received += len(chunk)
        if received - shown > PROGRESS_EVERY:
            shown = received
            box.caption(f"Receiving draft... {received} characters")

    return on_text


def _analyze_with_reviews(config: TenantConfig, location: Location, evidence: list[Evidence],
                          metrics: Metrics) -> tuple[AnalyzeResult, list[dict], ReviewsResult] | None:
    """Call 1 while the reviews load in parallel. Returns None (and sets the error) if the call fails."""
    stream_box = st.empty()
    with ThreadPoolExecutor(max_workers=1) as pool:
        reviews_future = pool.submit(get_recent_reviews, config, location, metrics)
        # If the reviews are already loaded, call 1 sees them; otherwise they go to call 2.
        early_reviews, early_sample = reviews_future.result()[:2] if reviews_future.done() else (None, "")
        try:
            raw, raw_outputs = analyze(config, evidence, early_reviews, early_sample, metrics,
                                       on_text=_progress(stream_box))
        except AgentError as exc:
            st.session_state.error = str(exc)
            run().raw_outputs += exc.raw_outputs
            return None
        reviews = reviews_future.result()
    stream_box.empty()
    return raw, raw_outputs, reviews


def run_analyze() -> None:
    config = tenant()
    location = get_location(config, active()["location_id"])
    checklist, notes, photos = _collect_inputs(config)
    evidence = build_evidence(checklist, notes, photos)
    if all(e.source == "checklist" for e in evidence):
        st.session_state.error = "Add at least one note or photo description before analyzing."
        return

    metrics = Metrics()
    st.session_state.metrics = metrics
    st.session_state.run = r = AuditRun(
        run_id=new_run_id(), tenant_id=config.tenant_id, location_id=location.location_id,
        consultant=active()["consultant"], created_at=datetime.now(timezone.utc),
        inputs={"checklist": checklist, "notes": notes, "photo_descriptions": photos},
        evidence=evidence, model=MODEL, prompt_versions=prompt_versions(), standards_version=standards_version(config),
    )

    with st.status("Analyzing your notes...", expanded=True) as status:
        outcome = _analyze_with_reviews(config, location, evidence, metrics)
        if outcome is None:
            save()     # the failed attempt, its error and its metrics go to the audit log
            status.update(label="Analysis failed", state="error")
            return
        raw, raw_outputs, (r.reviews, r.review_sample, r.reviews_source) = outcome
        r.raw_outputs += raw_outputs
        r.analyze_result, rejections = validate_analyze(raw, tenant=config, evidence=evidence, reviews=r.reviews)
        r.rejections += rejections
        save()
        status.update(label=f"Analysis done: {len(r.analyze_result.questions)} question(s), "
                            f"{len(r.analyze_result.draft_findings)} draft finding(s)", state="complete", expanded=False)

    st.session_state.error = None
    if r.analyze_result.questions:
        st.session_state.step = "clarify"
    else:
        run_finalize()


def run_finalize() -> None:
    config = tenant()
    r = run()
    questions = r.analyze_result.questions
    r.answers = {q.id: st.session_state.get(f"answer_{q.id}", "").strip() for q in questions}
    r.evidence = add_answers(r.evidence, questions, r.answers)
    with st.spinner("Writing findings and corrective actions..."):
        try:
            raw, raw_outputs = finalize(config, r.evidence, r.reviews, r.review_sample, st.session_state.metrics)
        except AgentError as exc:
            st.session_state.error = str(exc)
            r.raw_outputs += exc.raw_outputs
            save()
            return
    r.raw_outputs += raw_outputs
    r.result, rejections = validate_finalize(raw, tenant=config, evidence=r.evidence, reviews=r.reviews,
                                             questions=questions, answers=r.answers)
    r.rejections += rejections
    save()
    st.session_state.error = None
    st.session_state.step = "review"


# ---------- Views ----------

def view_setup() -> None:
    st.title("Field audit assistant")
    st.caption("Turn on-site observations into an evidence-backed audit report. You approve every finding.")
    configs = {tenant_id: load_tenant(tenant_id) for tenant_id in list_tenants()}
    st.session_state.setdefault("tenant_id", next(iter(configs)))
    tenant_id = st.selectbox("Brand", list(configs), format_func=lambda t: configs[t].brand_name, key="tenant_id",
                             persist_state="session")
    config = configs[tenant_id]
    location_ids = [loc.location_id for loc in config.locations]
    if st.session_state.get("location_id") not in location_ids:
        st.session_state.location_id = location_ids[0]
    st.selectbox("Location", location_ids, key="location_id",
                 format_func=lambda lid: get_location(config, lid).name, persist_state="session")
    st.text_input("Your name", key="consultant", placeholder="Consultant name", persist_state="session")
    st.button("Start audit", type="primary", width="stretch", on_click=start_audit, key="start",
              icon=":material/play_arrow:")
    st.button("Load sample notes (Wolf Creek demo)", width="stretch", on_click=load_sample, key="load_sample",
              icon=":material/description:")


def view_capture() -> None:
    config = tenant()
    location = get_location(config, active()["location_id"])
    st.title("Capture observations")
    st.caption(f"{config.brand_name} · {location.name} · {active()['consultant']}")
    with st.form("capture_form", border=False):
        for category in config.categories:
            with st.expander(category.name, expanded=True):
                st.segmented_control("Checklist", CHECKLIST_OPTIONS, key=f"check_{category.id}")
                st.text_area("Notes (one observation per line)", key=f"note_{category.id}", height=90)
                st.text_area("Photo description", key=f"photo_{category.id}", height=68,
                             placeholder="Describe what a photo would show")
        submitted = st.form_submit_button("Analyze notes", type="primary", width="stretch",
                                          icon=":material/auto_awesome:", key="analyze_submit")
    if submitted:
        run_analyze()
        st.rerun()
    st.button("Back", width="stretch", on_click=go, args=("setup",), key="back_setup")


def view_clarify() -> None:
    r = run()
    config = tenant()
    evidence = {e.id: e for e in r.evidence}
    st.title("A few questions")
    st.caption("Answer while you can still look again. Leave an answer blank if you can't check; "
               "that item will be marked for your judgment.")
    for q in r.analyze_result.questions:
        e = evidence.get(q.evidence_id)
        with st.container(border=True):
            st.caption(f"{q.evidence_id} · {category_name(config, e.category_id) if e else ''}")
            st.markdown(f"> {e.text if e else ''}")
            st.text_area(q.text, key=f"answer_{q.id}", height=80)
    st.caption(f"Also drafted: {len(r.analyze_result.draft_findings)} finding(s), "
               f"{len(r.analyze_result.observations)} observation(s).")
    if st.button("Finalize findings", type="primary", width="stretch", key="finalize",
                 icon=":material/task_alt:"):
        run_finalize()
        st.rerun()


def _render_badges(f: Finding) -> None:
    label, color = SEVERITY_BADGE[f.severity]
    with st.container(horizontal=True):
        st.badge(f"{label} severity", color=color)
        if f.tier != "customer_signal":      # customer signals are checks, not corrective actions with a deadline
            st.badge(f"Due in {days_label(f.deadline_days)}", color="gray", icon=":material/event:")
        if f.status != "pending":
            st.badge(f.status.capitalize(), color="red" if f.status == "rejected" else "green")


def _render_edit_form(f: Finding, rule: Rule | None) -> None:
    st.text_area("Finding (franchisee wording)", value=f.franchisee_text, key=f"edit_text_{f.id}")
    st.text_area("Corrective action", value=f.corrective_action, key=f"edit_action_{f.id}")
    levels = list(rule.severity) if rule else list(get_args(Severity))
    st.segmented_control("Severity", levels, default=f.severity, key=f"edit_sev_{f.id}")
    with st.container(horizontal=True):
        st.button("Save edit", type="primary", on_click=save_edit, args=(f.id,), key=f"save_{f.id}")
        st.button("Cancel", on_click=set_editing, args=(None,), key=f"cancel_{f.id}")


def _render_details(f: Finding, rule: Rule | None, evidence: dict[str, Evidence], reviews: dict[str, Review]) -> None:
    """Evidence, linked reviews, the matched rule and internal notes (consultant only)."""
    for eid in f.evidence_ids:
        e = evidence.get(eid)
        st.markdown(f"- **{eid}** ({source_label(e.source)}): {e.text}" if e else f"- {eid}")
    for rv in (reviews[rid] for rid in f.review_ids if rid in reviews):
        st.markdown(f"- **{rv.id}** (review, {rv.rating}/5, {rv.author}): {rv.text}")
    if rule:
        st.markdown(f"**Rule {rule.rule_id}:** {rule.standard}")
        st.caption(f"{f.severity}: {rule.severity.get(f.severity, '')} · AI can decide: "
                   f"{'yes' if rule.ai_can_decide else 'no'}")
    st.markdown(f"**Internal notes (never shown to the franchisee):** {f.consultant_notes}")


def _render_decision_buttons(f: Finding) -> None:
    with st.container(horizontal=True):
        st.button("Approve", type="primary", on_click=decide, args=(f.id, "approved"), key=f"approve_{f.id}",
                  icon=":material/check:")
        st.button("Edit", on_click=set_editing, args=(f.id,), key=f"edit_{f.id}", icon=":material/edit:")
        st.button("Reject", on_click=decide, args=(f.id, "rejected"), key=f"reject_{f.id}", icon=":material/close:")


def render_finding(f: Finding, config: TenantConfig, evidence: dict[str, Evidence], reviews: dict[str, Review]) -> None:
    category, rule = find_rule(config, f.rule_id) or (None, None)
    with st.container(border=True, key=f"card_{f.id}"):
        _render_badges(f)
        st.markdown(f"**{f.id} · {category.name if category else ''}**")
        if st.session_state.editing == f.id:
            _render_edit_form(f, rule)
            return
        st.write(f.franchisee_text)
        st.markdown(f"**Action:** {f.corrective_action}")
        with st.expander("Evidence, rule and internal notes"):
            _render_details(f, rule, evidence, reviews)
        _render_decision_buttons(f)


def _removable(kind: str, index: int, label: str, text: str) -> None:
    """One report item the consultant can remove before export (observation, review theme or gap)."""
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown(label)
        st.button("Remove", type="tertiary", icon=":material/close:", key=f"remove_{kind}_{index}",
                  on_click=remove_item, args=(kind, text))


def _render_reviews_panel(r: AuditRun) -> None:
    with st.container(border=True):
        st.subheader("Customer reviews", anchor=False)
        st.caption(f"{SOURCE_LABELS[r.reviews_source]} · {review_summary(r)}")
        if r.reviews_source == "demo_fixture":
            st.warning("Demo data: these reviews were not fetched live.", icon=":material/info:")
        if r.result.review_themes or r.result.gaps:
            st.caption("Themes and gaps appear in the report under customer context. Remove any you disagree with.")
        for i, theme in enumerate(r.result.review_themes):
            _removable("review_themes", i, f"Theme: {theme}", theme)
        for i, gap in enumerate(r.result.gaps):
            _removable("gaps", i, f"Gap: {gap}", gap)
        for rv in negative_reviews(r):
            st.markdown(f"- **{rv.id}** {rv.rating}/5 · {rv.publish_time.date()} · {rv.author}: {rv.text}")


def _render_rejections(r: AuditRun) -> None:
    with st.expander(f"Rejected by validation ({len(r.rejections)})"):
        if not r.rejections:
            st.caption("No model output was rejected by validation in this run.")
        for rej in r.rejections:
            subject = next((rej[k] for k in ("finding_id", "question_id", "review_id", "subject") if k in rej),
                           "observation")
            st.markdown(f"- {subject} ({rej['stage']}): {rej['reason']}")


def view_review() -> None:
    r = run()
    config = tenant()
    findings = r.result.findings
    evidence = {e.id: e for e in r.evidence}
    reviews = {rv.id: rv for rv in r.reviews}
    pending = [f for f in findings if f.status == "pending"]

    st.title("Review findings")
    st.caption(f"{len(findings)} finding(s) · {len(pending)} awaiting your decision")
    for tier, title in TIER_ORDER:
        group = [f for f in findings if f.tier == tier]
        if not group:
            continue
        st.subheader(f"{title} ({len(group)})", anchor=False)
        if tier == "customer_signal":
            st.caption("Based only on public reviews. Check on site before approving; these appear in the report "
                       "under customer context, not as audit findings.")
        for f in group:
            render_finding(f, config, evidence, reviews)

    st.subheader("Observations", anchor=False)
    if r.result.observations:
        st.caption("Shown to the franchisee as “no action needed”. Remove any that shouldn't be in the report.")
    for i, o in enumerate(r.result.observations):
        _removable("observations", i, f"{o.text} ({', '.join(o.evidence_ids)})", o.text)
    if not r.result.observations:
        st.caption("None recorded.")

    _render_reviews_panel(r)
    _render_rejections(r)

    st.button("Continue to report", type="primary", width="stretch", disabled=bool(pending),
              on_click=to_export, key="to_export", icon=":material/arrow_forward:")
    if pending:
        st.caption("Approve, edit, or reject every finding to continue.")


def view_export() -> None:
    r = run()
    data = report_data(r, tenant())
    st.title("Franchisee report")
    st.caption(f"Preview of what the franchisee sees · audit reference {r.run_id}")

    with st.container(border=True):
        st.markdown(f"**{data['brand']}** · {data['location_name']} · {data['visit_date']} · {data['consultant']}")
        c = data["counts"]
        st.markdown(f"{sum(c.values())} finding(s): {c['high']} high, {c['medium']} medium, {c['low']} low")
        for f in data["findings"]:
            st.markdown(f"**{f['id']}. {f['category']}** ({f['severity']}, due {f['deadline_date']})  \n"
                        f"{f['finding']}  \n*Action:* {f['action']}")
        if data["observations"]:
            st.markdown("**Observations:** " + " ".join(data["observations"]))
        st.caption(data["customer_context"]["disclaimer"])

    st.download_button("Download PDF report", data=build_pdf(data), file_name=f"audit_{r.run_id}.pdf",
                       mime="application/pdf", type="primary", width="stretch", key="dl_pdf",
                       icon=":material/picture_as_pdf:")
    st.download_button("Download DOCX (optional)", data=build_docx(data), file_name=f"audit_{r.run_id}.docx",
                       mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                       width="stretch", key="dl_docx", icon=":material/description:")
    with st.expander("Run metrics and audit log"):
        st.text(st.session_state.metrics.format_summary())
        st.caption(f"Audit log: {log_path(r).relative_to(ROOT).as_posix()} · model {r.model} · "
                   f"prompts {r.prompt_versions} · brand standards {r.standards_version}")
    st.button("Back to review", width="stretch", on_click=go, args=("review",), key="back_review")
    st.button("Start a new audit", width="stretch", on_click=reset, key="new_audit", icon=":material/restart_alt:")


# ---------- Router ----------
if st.session_state.error:
    st.error(st.session_state.error, icon=":material/error:")

{"setup": view_setup, "capture": view_capture, "clarify": view_clarify,
 "review": view_review, "export": view_export}[st.session_state.step]()
