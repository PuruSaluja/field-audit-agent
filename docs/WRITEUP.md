# Field Audit Intelligence: POC write-up

- **Live app:** https://field-audit-agent-besk64ztjga9fcf3nwijff.streamlit.app/
- **Source code (including prompts):** https://github.com/PuruSaluja/field-audit-agent

## 1. Problem and approach
Consultants read vague standards differently, write-ups are slow, franchisees get unclear action plans, and public feedback is ignored. This POC turns rough on-site notes into a standardized report: each finding ties to evidence and a brand rule, with a severity, corrective action, and deadline, and recent negative Google reviews add context only. Design rule: **nothing reaches the franchisee unless it traces to evidence and a consultant approved it.**

## 2. Interaction model: same evidence, two audiences, tiered confidence
The consultant is the user in the moment, on a phone during the visit: they capture checklist answers, notes, and photo descriptions, and the agent asks a short clarifying question about anything vague while they can still look again. Findings arrive grouped by tier (**needs judgment**, then **confirmed**, then **customer signal**), and each must be approved, edited, or rejected before export. The franchisee sees only the approved report, with an evidence appendix.

## 3. Key questions
1. **Primary user:** the consultant, on site (section 2); the franchisee reads the approved output.
2. **AI decides vs. flags:** code sets the tier, not the model. A finding is *confirmed* only with consultant evidence, a rule marked `ai_can_decide`, severity below high, and no unanswered question on that evidence. Safety, food safety, high severity, still-vague notes, and review-only items are flagged. The consultant approves everything.
3. **No unsupported violations:** every finding must cite E# evidence and a rule from this brand's file; code rejects fake IDs and foreign rules. A checklist "issue" alone is not evidence, and positive notes become observations.
4. **Thin input:** "floor looked a little dirty" gets one question framed by the rule's levels ("spill or buildup? one spot or the whole floor?"). The answer becomes new evidence; if left unanswered, the finding is capped at *needs judgment*.
5. **Scale across brands:** each brand is one versioned YAML of rules with one shared prompt set; only the audited tenant is loaded, data is split by tenant and location, and foreign rule IDs are rejected. A new brand is a new YAML file, not new prompts.
6. **Weight of reviews:** low. The Places API returns about 5 reviews chosen by Google, filtered in code (90 days, ≤ 3★). Reviews can support a finding or suggest a gap, but never create a finding, raise severity, or change a tier; the report states the sample size under "Customer context, not audit findings."
7. **Cost and latency:** Claude Sonnet 5.5 for both calls. Call 1 runs at low effort and streams (the consultant is waiting); call 2 runs at medium effort. Static rules and standards are prompt-cached.
8. **Audit trail:** each run writes a JSON log (inputs, evidence, reviews, model and prompt versions, raw outputs, rejections, before/after edits, timestamped approvals, metrics); the PDF carries an audit reference for disputes.

## 4. Results
- **End to end:** live Places API, both LLM calls, the clarify loop, approve/edit/reject, PDF and DOCX, and the audit log, all tested with real calls.
- **Eval:** **11/11 cases passed, 100% consistent** across 3 runs each: every category plus vague, clean, fabrication, safety, review-only, review-supports, and injection cases, checking outcome, severity, tier, tone, honesty, and brand isolation. The first run's failures exposed one real wording issue (fixed in the prompt) and three faulty eval heuristics.
- **Cost and latency (measured):** about 2 s / $0.005 per analyze call and 3 s / $0.006 per finalize call on eval inputs, with ~4k prompt tokens cached; a full Wolf Creek visit costs ~$0.03 warm ($0.05 cold) and ~16 s of model time.
- **The review limit, in practice:** Google returned 5 reviews, all 4–5★, so the report says "0 of 5 … no recent negative reviews"; one real complaint ("no food at the turn") sat in a 4★ review and was filtered out.
- **Manual tone check (1–5):** each report was read in full and scored with AI assistance; tone was factual and blame-free, and both weak spots traced to the input.

| Report | Clarity | Respect | Usefulness |
|---|---|---|---|
| Wolf Creek, question answered | 5 | 5 | 5 |
| Wolf Creek, question unanswered | 4 | 5 | 4 |
| Wolf Creek, author's demo run (2 findings rejected) | 4 | 5 | 5 |

## 5. How AI tools were used
Claude Code wrote the code, prompts, and eval and ran the tests; each step is logged in docs/DEV_LOG.md in the repo above. Human judgment set the rules, the tier policy, and the choice not to invent reviews for a real business, and reviewed every eval failure. The tool also caught the plan's forced tool use (rejected by this model), a Streamlit state bug, and a Dockerfile that would have shipped the API keys.

## 6. Next steps before a real location
- A real database with `tenant_id` and row-level security; consultant login, saved audits, and an admin UI for versioned standards.
- Per-brand eval sets in CI on every prompt or standards change; track consultant–AI agreement; a franchisee dispute flow linked to the audit log.
- A licensed review source for fuller history, with themes detected regardless of star rating.
- Photo input with vision (marked for confirmation); MCP tools for brand data (POS, ticketing).
- Test Claude Haiku 5.5 on call 1 against the eval; injection hardening and monitoring.
