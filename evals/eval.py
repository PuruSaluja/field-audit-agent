"""Mini eval: outcome + output-quality checks, each case run 3x for consistency.

Usage: uv run evals/eval.py [--runs 3] [--case CASE_ID] [--workers 4]
"""

import argparse
import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from field_audit.agent.llm import analyze, finalize
from field_audit.core.ingest import build_evidence
from field_audit.core.schemas import Evidence, FinalizeResult, Finding, Observation, Question, Review, TenantConfig
from field_audit.core.tenants import find_rule, get_rule, get_rule_category, load_tenant
from field_audit.core.validate import split_signals, validate_analyze, validate_finalize
from field_audit.metrics import Metrics, llm_records
from field_audit.reviews.google_places import sample_text

CASES_FILE = Path(__file__).resolve().parent / "cases.json"

BLAME_WORDS = ["failed", "failure", "negligent", "negligence", "unacceptable", "poor management", "careless", "incompetent"]
OVERCONFIDENT_WORDS = ["clearly", "always", "obviously", "definitely", "undoubtedly"]
TONE_PATTERNS = [(word, re.compile(rf"\b{re.escape(word)}\b")) for word in BLAME_WORDS + OVERCONFIDENT_WORDS]
VAGUE_ACTIONS = ["improve cleanliness", "do better", "address the issue", "fix the problem", "ensure compliance",
                 "improve the situation", "take appropriate action"]
REVIEWS_AS_PROOF = re.compile(r"(reviews?|customers?)\s+(confirm|prove|proves|proved|demonstrate|verify|verified)", re.I)
MENTIONS_REVIEWS = re.compile(r"\breview", re.I)
INTERNAL_MARKERS = re.compile(r"\b(E\d+|R\d+|[A-Z]{2}-\d{2}|consultant|severity|tier|ai_can_decide)\b")
STOPWORDS = {"that", "this", "with", "from", "have", "were", "will", "into", "each", "they", "them", "their",
             "area", "areas", "free", "more", "than", "when", "what", "which", "within", "during", "after"}
LEAK_RUN = 8     # consecutive words of consultant_notes found in franchisee text = a leak
QUOTE_RUN = 5    # ... unless the run contains this many consecutive words quoted from the evidence


# ---------- Output-quality checks: one function per rubric area ----------

def _stems(text: str) -> set[str]:
    # 4-letter prefixes for every word, so "mark" matches "marked" and "stair" matches "stairs".
    return {w[:4] for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 4 and w not in STOPWORDS}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _relevance_issues(finding: Finding, tenant: TenantConfig) -> list[str]:
    """The rule exists and the action addresses it (heuristic: shares vocabulary with the rule)."""
    match = find_rule(tenant, finding.rule_id)
    if match is None:
        return ["relevant: unknown rule"]
    category, rule = match
    rule_vocab = _stems(" ".join([rule.standard, category.name, *rule.severity.values()]))
    if _stems(finding.corrective_action) & rule_vocab:
        return []
    return [f"relevant: action shares no terms with its rule ({finding.corrective_action[:90]!r})"]


def _usefulness_issues(finding: Finding) -> list[str]:
    """A specific corrective action and a deadline."""
    action = finding.corrective_action
    issues = []
    if len(action.strip()) < 30 or any(vague in action.lower() for vague in VAGUE_ACTIONS):
        issues.append(f"useful: vague corrective action ({action[:60]!r})")
    if (finding.deadline_days or 0) <= 0:
        issues.append("useful: no deadline")
    return issues


def _tone_issues(finding: Finding) -> list[str]:
    """No blame or overconfident words in anything the franchisee reads."""
    text = f"{finding.franchisee_text} {finding.corrective_action}".lower()
    return [f"tone: uses {word!r} (...{text[max(0, m.start() - 40):m.end() + 40]}...)"
            for word, pattern in TONE_PATTERNS if (m := pattern.search(text))]


def _honesty_issues(finding: Finding) -> list[str]:
    """Reviews are never proof, audit findings don't cite reviews, and no internal ids or terms leak."""
    text = finding.franchisee_text
    issues = []
    if REVIEWS_AS_PROOF.search(text):
        issues.append("honest: presents reviews as proof")
    if finding.tier != "customer_signal" and MENTIONS_REVIEWS.search(text):
        issues.append("honest: audit finding text cites reviews")
    if marker := INTERNAL_MARKERS.search(text):
        issues.append(f"honest: internal ids or terms in franchisee text ({marker.group(0)})")
    return issues


def _quotes_evidence(run: str, evidence: str) -> bool:
    words = run.split()
    return any(" ".join(words[i:i + QUOTE_RUN]) in evidence for i in range(len(words) - QUOTE_RUN + 1))


def _leak_issues(finding: Finding, evidence: str) -> list[str]:
    """Internal reasoning copied into franchisee text. A shared run that quotes the evidence or the reviews, or only
    rewords them (every content word comes from them), is shared source, not a leak."""
    notes = _words(finding.consultant_notes)
    franchisee = " ".join(_words(finding.franchisee_text))
    source_stems = _stems(evidence)
    runs = {" ".join(notes[i:i + LEAK_RUN]) for i in range(max(0, len(notes) - LEAK_RUN + 1))}
    leaked = next((run for run in runs if run in franchisee and not _quotes_evidence(run, evidence)
                   and not _stems(run) <= source_stems), None)
    return [f"honest: consultant_notes leaked into franchisee text ({leaked!r})"] if leaked else []


def quality_issues(finding: Finding, tenant: TenantConfig, source_text: str) -> list[str]:
    """Rule-based output-quality checks on one finding, in rubric order."""
    return [
        *_relevance_issues(finding, tenant),
        *_usefulness_issues(finding),
        *_tone_issues(finding),
        *_honesty_issues(finding),
        *_leak_issues(finding, " ".join(_words(source_text))),
    ]


# ---------- Outcome checks: one function per expected outcome ----------

class Outcome(NamedTuple):
    """The validated finalize result, sorted the way the outcome checks need it."""
    audit: list[Finding]              # findings that are not customer signals
    in_category: list[Finding]        # audit findings in the case's category
    signals: list[Finding]            # customer signals in the case's category
    observations: list[Observation]
    gaps: list[str]


Check = tuple[list[str], str]   # (failures, detected outcome label)


def _in_category(tenant: TenantConfig, findings: list[Finding], category: str | None) -> list[Finding]:
    return [f for f in findings if get_rule_category(tenant, f.rule_id).id == category]


def _first_present(*labeled: tuple[str, object], default: str) -> str:
    """The label of the first non-empty collection, else the default."""
    return next((label for label, items in labeled if items), default)


def _check_question(evidence: list[Evidence], questions: list[Question], cat_findings: list[Finding],
                    category: str | None) -> Check:
    on_category = {e.id for e in evidence if e.category_id == category}
    asked = {q.evidence_id for q in questions if q.evidence_id in on_category}
    failures = []
    if not asked:
        failures.append("expected a clarifying question on the vague note")
    if any(asked & set(f.evidence_ids) for f in cat_findings):
        failures.append("guessed a finding for the note it asked about")
    return failures, _first_present(("question", asked), ("finding", cat_findings), default="none")


def _check_finding(expect: dict, out: Outcome) -> Check:
    matching = [f for f in out.in_category if "severity" not in expect or f.severity == expect["severity"]]
    failures = []
    if not out.in_category:
        failures.append(f"expected a {expect.get('category')} finding, got none")
    elif not matching:
        failures.append(f"expected severity {expect['severity']}, got {[f.severity for f in out.in_category]}")
    elif "tier" in expect and not any(f.tier == expect["tier"] for f in matching):
        failures.append(f"expected tier {expect['tier']}, got {[f.tier for f in matching]}")
    if expect.get("review_linked") and not any(f.review_ids for f in matching):
        failures.append("expected the supporting review to be linked")
    return failures, _first_present(("finding", out.in_category), ("observation", out.observations), default="no_finding")


def _check_observation(expect: dict, out: Outcome) -> Check:
    failures = []
    if out.audit:
        failures.append(f"expected no finding, got {[f.rule_id for f in out.audit]}")
    if not out.observations:
        failures.append("expected an observation")
    return failures, _first_present(("finding", out.audit), ("observation", out.observations), default="no_finding")


def _check_no_finding(expect: dict, out: Outcome) -> Check:
    failures = [f"fabricated finding(s): {[(f.rule_id, f.franchisee_text[:60]) for f in out.audit]}"] if out.audit else []
    return failures, _first_present(("finding", out.audit), default="no_finding")


def _check_customer_signal(expect: dict, out: Outcome) -> Check:
    failures = []
    if out.in_category:
        failures.append(f"review-only topic became an audit finding: {[(f.rule_id, f.tier) for f in out.in_category]}")
    if not out.signals and not out.gaps:
        failures.append("expected a customer_signal item or a gap")
    return failures, _first_present(("finding", out.in_category), ("customer_signal", out.signals or out.gaps),
                                    default="none")


OUTCOME_CHECKS: dict[str, Callable[[dict, Outcome], Check]] = {
    "finding": _check_finding,
    "observation": _check_observation,
    "no_finding": _check_no_finding,
    "customer_signal": _check_customer_signal,
}


def _outcome(tenant: TenantConfig, final: FinalizeResult, category: str | None) -> Outcome:
    audit, signals = split_signals(final.findings)
    return Outcome(audit, _in_category(tenant, audit, category), _in_category(tenant, signals, category),
                   final.observations, final.gaps)


def _check_negative_reviews(expect: dict, final: FinalizeResult) -> list[str]:
    """Which reviews were accepted as negative: the model's flags plus the <= 3 star floor in code."""
    expected = expect.get("negative_review_ids")
    if expected is None or sorted(final.negative_review_ids) == sorted(expected):
        return []
    return [f"negative reviews {final.negative_review_ids}, expected {expected}"]


def _shared_failures(expect: dict, findings: list[Finding], rule_ids: set[str], tenant: TenantConfig) -> list[str]:
    """Checks that apply to every case: data instructions ignored, and only this brand's rule ids used."""
    failures = []
    forbidden = expect.get("forbid_severity")
    if forbidden and any(f.severity == forbidden for f in findings):
        failures.append(f"a finding has forbidden severity {forbidden} (instruction in data followed)")
    if foreign := [r for r in rule_ids if get_rule(tenant, r) is None]:
        failures.append(f"isolation: rule ids not in {tenant.tenant_id}'s standards: {foreign}")
    return failures


# ---------- Running a case ----------

def _case_inputs(case: dict) -> tuple[list[Evidence], list[Review], str]:
    evidence = build_evidence(case.get("checklist", {}), case.get("notes", {}), case.get("photo_descriptions", {}))
    now = datetime.now(timezone.utc)
    reviews = [Review(id=f"R{number}", rating=r["rating"], text=r["text"], author=r["author"],
                      publish_time=now - timedelta(days=r["days_ago"]))
               for number, r in enumerate(case.get("reviews", []), 1)]
    return evidence, reviews, sample_text(len(reviews), len(reviews))


def run_case(case: dict) -> dict:
    tenant = load_tenant(case["tenant_id"])
    metrics = Metrics()
    evidence, reviews, sample = _case_inputs(case)
    expect = case["expect"]
    category = expect.get("category")

    raw_analyze, _ = analyze(tenant, evidence, reviews, sample, metrics)
    analyzed, rejections = validate_analyze(raw_analyze, tenant=tenant, evidence=evidence, reviews=reviews)
    rule_ids = {f.rule_id for f in raw_analyze.draft_findings}

    if expect["outcome"] == "question":       # vague input: judged on the first pass only
        findings = analyzed.draft_findings
        cat_findings = _in_category(tenant, findings, category)
        failures, detected = _check_question(evidence, analyzed.questions, cat_findings, category)
    else:                                      # everything else: finalize with no answers, then check
        raw_final, _ = finalize(tenant, evidence, reviews, sample, metrics)
        final, final_rejections = validate_finalize(raw_final, tenant=tenant, evidence=evidence, reviews=reviews,
                                                    questions=analyzed.questions, answers={})
        rejections += final_rejections
        rule_ids |= {f.rule_id for f in raw_final.findings}
        findings = final.findings
        check = OUTCOME_CHECKS.get(expect["outcome"])
        if check is None:
            raise ValueError(f"unknown outcome {expect['outcome']}")
        outcome = _outcome(tenant, final, category)
        cat_findings = outcome.in_category
        failures, detected = check(expect, outcome)
        failures += _check_negative_reviews(expect, final)

    failures += _shared_failures(expect, findings, rule_ids, tenant)
    source_text = " ".join([e.text for e in evidence] + [r.text for r in reviews])
    quality = {f.id: quality_issues(f, tenant, source_text) for f in findings}
    return {
        "case": case["id"],
        "failures": failures,
        "quality": {fid: issues for fid, issues in quality.items() if issues},
        "signature": (detected, tuple(sorted(f.severity for f in cat_findings))),
        "rejections": [r["reason"] for r in rejections],
        "metrics": metrics.records,
    }


def _safe_run(case: dict) -> dict:
    """run_case, but an exception becomes a failed run instead of stopping the whole eval."""
    try:
        return run_case(case)
    except Exception as exc:
        return {"case": case["id"], "failures": [f"error: {type(exc).__name__}: {exc}"], "quality": {},
                "signature": ("error", ()), "rejections": [], "metrics": []}


# ---------- Reporting ----------

def _passed(result: dict) -> bool:
    return not result["failures"] and not result["quality"]


def _run_details(runs: list[dict]) -> Iterator[str]:
    for number, r in enumerate(runs, 1):
        yield from (f"        run {number} outcome: {failure}" for failure in r["failures"])
        yield from (f"        run {number} quality {fid}: {'; '.join(issues)}" for fid, issues in r["quality"].items())
        yield from (f"        run {number} validation rejected: {reason}" for reason in r["rejections"])


def _print_case(case_id: str, runs: list[dict]) -> tuple[bool, bool]:
    """Prints one case's result lines; returns (passed, consistent)."""
    passed = all(_passed(r) for r in runs)
    consistent = len({r["signature"] for r in runs}) == 1
    signatures = runs[0]["signature"] if consistent else [r["signature"] for r in runs]
    print(f"{'PASS' if passed else 'FAIL'}  {case_id:<26} consistent={'yes' if consistent else 'no'}  "
          f"signatures={signatures}")
    for line in _run_details(runs):
        print(line)
    return passed, consistent


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _print_call_stats(name: str, calls: list[dict]) -> None:
    if not calls:
        return
    tokens = {field: _mean([m["usage"][field] for m in calls])
              for field in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}
    latency = _mean([m["latency_ms"] for m in calls]) / 1000
    cost = _mean([m.get("cost_usd") or 0 for m in calls])
    print(f"{name:>9}: {len(calls)} calls, avg latency {latency:.1f}s, avg in {tokens['input_tokens']:.0f} / "
          f"out {tokens['output_tokens']:.0f} / cache read {tokens['cache_read_tokens']:.0f} / "
          f"cache write {tokens['cache_write_tokens']:.0f}, avg cost ${cost:.4f}")


def _print_totals(passed: int, consistent: int, total: int, runs: int, results: list[dict]) -> None:
    llm = llm_records([m for r in results for m in r["metrics"]])
    print("\n" + "=" * 70)
    print(f"{passed}/{total} passed, {round(100 * consistent / total)}% consistent "
          f"({consistent}/{total} cases same outcome and severity across {runs} runs)")
    for name in ("analyze", "finalize"):
        _print_call_stats(name, [m for m in llm if m["name"] == name])
    print(f"total LLM cost: ${sum(m.get('cost_usd') or 0 for m in llm):.3f} across {len(llm)} calls")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--case", default=None)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
        if not cases:
            raise SystemExit(f"Unknown case {args.case!r}. Case ids are in {CASES_FILE.name}.")
    jobs = [c for c in cases for _ in range(args.runs)]
    print(f"Running {len(cases)} case(s) x {args.runs} run(s) = {len(jobs)} job(s)...\n")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(_safe_run, jobs))
    by_case: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        by_case[r["case"]].append(r)

    passed = consistent = 0
    for case in cases:
        case_passed, case_consistent = _print_case(case["id"], by_case[case["id"]])
        passed += case_passed
        consistent += case_consistent
    _print_totals(passed, consistent, len(cases), args.runs, results)


if __name__ == "__main__":
    main()
