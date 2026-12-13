# Field Audit Intelligence: POC write-up

- **Live app:** https://field-audit-agent-besk64ztjga9fcf3nwijff.streamlit.app/
- **Source code (including prompts):** https://github.com/PuruSaluja/field-audit-agent

## 1. Problem and approach
Consultants read vague standards differently, write-ups are slow, franchisees get unclear action plans, and public feedback is ignored. This POC turns rough on-site notes into a standardized report where each finding ties to evidence and a brand rule, with severity, action, and deadline; Google reviews add context only. Design rule: **nothing reaches the franchisee unless it traces to evidence and a consultant approved it.**

## 2. Interaction model: same evidence, two audiences, tiered confidence
The consultant is the user in the moment, on a phone during the visit: they capture checklist answers, notes, and photo descriptions, and the agent asks a short clarifying question about anything vague while they can still look again. Findings arrive grouped by tier (**needs judgment**, **confirmed**, **customer signal**), and each must be approved, edited, or rejected before export; observations and review themes can be removed. The franchisee sees only the approved report, with an evidence appendix. **Why this model:** a pure chat is slow on site and lets each consultant phrase things differently, which undermines standardization; a pure form can't handle vague notes. So the form keeps input standardized, the AI asks only when a note is too vague to judge, and the tiered review puts human attention where the risk is highest.

## 3. Key questions
1. **Primary user:** the consultant, on site; the franchisee reads the approved output.
2. **AI decides vs. flags:** code sets the tier, not the model. A finding is *confirmed* only with consultant evidence, a rule marked `ai_can_decide`, severity below high, and no unanswered question on that evidence. Safety, food safety, high severity, still-vague notes, and review-only items are flagged.
3. **No unsupported violations:** every finding must cite E# evidence and a rule from this brand's file; code rejects fake IDs, foreign rules, and findings backed only by a checklist "issue". Positive notes become observations.
4. **Thin input:** "floor looked a little dirty" gets one question framed by the rule's levels ("spill or buildup? one spot or the whole floor?"). The answer becomes new evidence; if left unanswered, the finding is capped at *needs judgment*.
5. **Scale across brands:** each brand is one versioned YAML of rules with one shared prompt set; only the audited tenant is loaded, data is split by tenant and location, and foreign rule IDs are rejected. A new brand is a new YAML file, not new prompts.
6. **Weight of reviews:** low. Google returns at most 5 reviews, chosen by relevance, not date. Code keeps the last 90 days; the AI flags complaints at any rating, and ≤ 3★ always counts as negative. Reviews can support a finding or suggest a gap, but never create a finding, raise severity, or change a tier; the report states the returned, recent, and negative counts under "Customer context, not audit findings."
7. **Cost and latency:** Claude Sonnet 5.5 for both calls. Call 1 runs at low effort and streams while the consultant waits; call 2 at medium effort. Static rules and standards are prompt-cached.
8. **Audit trail:** each run writes a JSON log (inputs, evidence, reviews, model, prompt and brand-standards versions, raw outputs, rejections, edits, approvals, metrics); the PDF carries an audit reference and the standards version for disputes.

## 4. Results
- **End to end:** live Places API, both LLM calls, clarify loop, approve/edit/reject, PDF/DOCX, and audit log, tested with real calls.
- **Eval:** **12/12 cases passed, 100% consistent** across 3 runs each: every category plus vague, clean, fabrication, safety, review-only, review-supports, complaint-in-a-4★-review, and injection cases, checking outcome, severity, tier, tone, honesty, and brand isolation.
- **Cost and latency (measured):** about 2 s / $0.004 per analyze call and 3 s / $0.006 per finalize call on eval inputs, with ~4.4k prompt tokens cached; a full Wolf Creek visit costs ~$0.04 warm and ~22 s of model time.
- **The review limit, in practice:** of 5 reviews returned (all 4–5★), 4 were recent; the AI flagged the two 4★ ones that complain (no food or cold beer at the turn, warm drinks) and linked them to the snack-bar finding. A star-only filter missed both.
- **Manual tone check (1–5):** each report was read in full and scored with AI assistance; tone was blame-free, and both weak spots traced to the input.

| Report | Clarity | Respect | Usefulness |
|---|---|---|---|
| Wolf Creek, question answered | 5 | 5 | 5 |
| Wolf Creek, question unanswered | 4 | 5 | 4 |
| Wolf Creek, author's demo run (2 findings rejected) | 4 | 5 | 5 |

## 5. How AI tools were used
Claude Code wrote the code, prompts, and eval and ran the tests; each step is logged in docs/DEV_LOG.md in the repo above. Human judgment set the rules and tier policy, chose not to invent reviews for a real business, and reviewed every eval failure. It also caught the plan's forced tool use (rejected by this model) and a Dockerfile that would have shipped the API keys.

## 6. Next steps before a real location
In priority order:
1. **Before going live (trust first):** per-brand evals in CI, login and saved audits, a franchisee dispute flow, injection hardening and monitoring.
2. **Scale:** first 1 → N locations of one brand, where shared standards make prompt caching (the provider-side KV cache) pay off more per visit; then other brands and industries with the same agent and different standards, 1 tenant = 1 brand, isolated by row-level security or a database per brand, with no cross-brand data sharing.
3. **Hybrid interaction and images:** a chat mode beside the checklist for free-form notes and "why this severity?" questions; real photos via vision, always confirmed by the consultant.
4. **Model routing:** Claude Haiku 5.5 for simple first passes, Sonnet for final findings, only where evals hold.
5. **More customer signal:** Google Business Profile API (full review history, for listings the brand manages), then Yelp and Reddit, within their terms; still context only.
