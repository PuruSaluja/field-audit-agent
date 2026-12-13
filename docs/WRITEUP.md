# Field Audit Intelligence: POC write-up

- **Live app:** https://field-audit-agent-besk64ztjga9fcf3nwijff.streamlit.app/
- **Source code (including prompts):** https://github.com/PuruSaluja/field-audit-agent

## 1. Problem and approach
BroadPeak's brands set standards, franchisees run locations, and field consultants audit them. Today, vague standards are read differently by each consultant, write-ups are slow, action plans are unclear, and public feedback is ignored. This POC helps a consultant turn rough on-site notes into a standardized report: each finding is tied to evidence and a brand rule, with a severity, a corrective action, and a deadline. Recent negative Google reviews are added as context only. The design rule: **nothing reaches the franchisee unless it traces to evidence and a consultant approved it.**

## 2. Interaction model: same evidence, two audiences, tiered confidence
The consultant is the user in the moment, on a phone during the visit. They capture checklist answers, notes, and photo descriptions. The agent asks a short clarifying question about anything vague, while the consultant can still walk back and look. Findings then arrive grouped by tier: **needs judgment** first, then **confirmed**, then **customer signal**. Every finding must be approved, edited, or rejected before export. The franchisee sees only the approved report: plain-language findings, actions, deadline dates, and an evidence appendix. Internal reasoning never appears.

## 3. Key questions
1. **Primary user:** the consultant, on site. The franchisee is the reader of the approved output.
2. **AI decides vs. flags:** code sets the tier, not the model. A finding is *confirmed* only when all of these hold: consultant evidence, a rule with `ai_can_decide: true`, severity below high, and no unanswered question on that evidence. Safety, food safety, high severity, still-vague notes, and review-only items are flagged. The consultant approves everything.
3. **No unsupported violations:** every finding must cite E# evidence and a rule from this brand's file. Code rejects fake IDs and foreign rules. A checklist "issue" alone is not enough evidence, and positive notes become observations. The eval includes a fabrication test and an injection test.
4. **Thin input:** "floor looked a little dirty" gets one question framed by the rule's levels ("spill or buildup? one spot or the whole floor?"). The answer becomes new evidence (E16). If the question is left unanswered, the finding is capped at *needs judgment*.
5. **Scale across brands:** each brand is one versioned YAML of rules, with one shared prompt set. Only the tenant being audited is loaded; logs and caches are split by tenant and location. Code rejects any rule ID that isn't in the audited brand's file, and every eval run checks this. The POC ships one brand (Wolf Creek); adding a brand means adding a YAML file, not new prompts.
6. **Weight of reviews:** low. The Places API returns about 5 reviews chosen by Google. Filtering (90 days, ≤ 3★) happens in code. Reviews can support a finding or suggest a gap, but never create a finding, raise severity, or change a tier, and code enforces this. The report states the sample size and labels the section "Customer context, not audit findings."
7. **Cost and latency:** Claude Sonnet 5.5 for both calls. Call 1 runs at low effort (the consultant is waiting) and streams; call 2 runs at medium effort. Static rules and standards are prompt-cached. Measured numbers are in section 4.
8. **Audit trail:** each run writes a JSON log covering inputs, evidence, reviews and their source, model and prompt versions, raw outputs, validation rejections, every before/after edit, approvals with timestamps, and metrics. The PDF carries an audit reference for disputes.

## 4. Results
- **End to end:** live Places API, both LLM calls, the clarify loop, approve/edit/reject, PDF and DOCX, and the audit log. Tested headlessly with real calls.
- **Eval:** **11/11 cases passed, 100% consistent** (same outcome and severity in all 3 runs). It covers 11 cases, each run 3 times: one or more per category, plus vague, clean, fabrication, safety, review-only, review-supports, and injection; every run also checks that only this brand's rule IDs are used. The first full run had 2 failing cases. Reading the failures turned up one real wording problem ("clearly mark", fixed in the prompt) and three faulty eval heuristics (fixed in the checks). Checks cover outcome, severity, and tier, plus relevance, specific actions, banned blame and overconfident words, reviews-as-proof, and leaked notes.
- **Cost and latency (measured):** on small eval inputs, call 1 averaged 2.0 s and $0.005, and call 2 averaged 3.0 s and $0.006, with about 4k prompt tokens per call served from cache (the full 63-call eval cost $0.34). A full Wolf Creek visit (15 evidence items, 4 findings) costs about $0.03 with a warm cache ($0.05 cold) and about 16 s of model time across both calls.
- **The review limit, in practice:** the live listing (4.0★, 382 reviews) returned 5 reviews, all 4–5★, so the report says "0 of 5 … no recent negative reviews." One real complaint ("no food at the turn") sat inside a 4★ review, and the ≤ 3★ rule dropped it. A licensed review source and rating-independent theme detection are listed in next steps.
- **Manual tone check (3 reports, 1–5):** each report was read in full and scored against the rubric with AI assistance. The tone was factual and blame-free throughout. Both weak spots come from the input, not the model: a vague note left unanswered stays vague in the report, and a note typed into the wrong field shows up as an awkward observation.

| Report | Clarity | Respect | Usefulness |
|---|---|---|---|
| Wolf Creek, question answered | 5 | 5 | 5 |
| Wolf Creek, question unanswered | 4 | 5 | 4 |
| Wolf Creek, author's demo run (2 findings rejected) | 4 | 5 | 5 |

## 5. How AI tools were used
Claude Code scaffolded every module, wrote the Places client, prompts, and eval, and drove the tests. `DEV_LOG.md` lists each step. AI help was fastest on boilerplate and test harnesses. Human judgment set the rules, the tier policy, and the decision not to invent reviews for a real business, and reviewed each eval failure before anything changed. The tool also caught a few problems:
- the plan's forced tool use, which this model rejects
- a Streamlit state bug
- a Dockerfile that would have shipped the API keys

## 6. Next steps before a real location
- Real database with `tenant_id` and row-level security (a database per brand where contracts require it).
- Consultant login, saved and resumable audits, and an admin UI for versioned standards.
- Per-brand eval sets in CI on every prompt or standards change; track consultant–AI agreement.
- A franchisee dispute flow linked to the audit log.
- Photo input with vision, always marked for confirmation.
- A licensed review source for fuller history and themes regardless of rating.
- MCP tools for brand data sources (POS, ticketing).
- Test Claude Haiku 5.5 on call 1 against the eval.
- Injection hardening and production monitoring.
