# Field Audit Intelligence: POC write-up

- **Live app:** https://field-audit-agent-besk64ztjga9fcf3nwijff.streamlit.app/
- **Source code (including prompts):** https://github.com/PuruSaluja/field-audit-agent

**Summary.** A phone-first assistant that turns a consultant's checklist answers, notes, and photo descriptions into a standardized report where every finding cites evidence and a brand rule; reviews add context, never proof. It passes a 12-case eval and costs about 4 cents a visit. Design rule: **no finding reaches the franchisee without evidence and a consultant's approval.**

## 1. Approach
**Architecture: a fixed two-step workflow, not an open-ended agent.** Each note becomes numbered evidence (E1, E2, …). AI call 1 drafts findings and observations and asks about anything vague; after the consultant answers, AI call 2 writes the findings, actions, and review themes. Code then checks every ID, rule, severity, deadline, and tier, and the consultant approves, edits, or rejects each finding before the PDF and log are made. The model reads and writes; anything that must be predictable is plain code, and the rulebook fits in the prompt (no retrieval).

**Interaction model: same evidence, two audiences, tiered confidence.** The consultant works on a phone during the visit; the franchisee sees only the approved report and evidence appendix. Findings arrive as *needs judgment*, *confirmed*, or *customer signal*; observations and themes can be removed. **Why:** chat is slow on site and lets each consultant phrase things differently; a plain form can't handle vague notes. The form standardizes input; the AI asks only about vague notes.

**Failure handling.** If Google fails, the audit continues and says so; if the AI is unreachable, notes are kept and a retry is safe; double taps never duplicate records; failures are logged.

## 2. Key questions
1. **Primary user: the consultant, on site.** The franchisee reads only the approved output.
2. **AI decides vs. flags: code sets the tier, not the model.** *Confirmed* needs consultant evidence, a rule the brand marks AI-decidable, severity below high, and no open question. Safety, food safety, high severity, vague notes, and review-only items go to a person; all need approval.
3. **Unsupported violations: rejected in code.** Findings must cite evidence IDs and a rule from this brand; code rejects unknown IDs, other brands' rules, and findings backed only by a ticked "issue" box. Code checks that evidence exists, not that it supports the claim; the consultant does that. Positive notes become observations.
4. **Thin input: ask, don't guess.** "Floor looked a little dirty" gets one question built from the rule's levels ("a spill or buildup? one spot or the whole floor?"). The answer becomes evidence; if unanswered, the finding stays *needs judgment*.
5. **Many brands: rules are data.** Each brand is one versioned YAML rulebook; prompts are shared. Only the audited brand is loaded, data is split by brand and location, and other brands' rule IDs are rejected. A new brand is a new file, not new prompts.
6. **Weight of reviews: low, and stated.** *Which ones:* Google returns at most 5 reviews, chosen by relevance, not date; code keeps the last 90 days; the AI flags complaints at any rating, and ≤ 3★ always counts. *How much they count:* they can support a finding or suggest a topic to check, but never create one, raise severity, or change a tier, and reports show the returned, recent, and negative counts as "customer context, not audit findings."
7. **Cost and latency: one mid-size model, used sparingly.** Claude Sonnet 5.5 for both calls (half Opus 5.5's per-token price; others not benchmarked): call 1 at low effort, streamed while the consultant waits; call 2 at medium. Rules and rulebook are cached: ~$40 per 1,000 visits.
8. **Audit trail: one log per visit** (inputs, evidence, reviews, model, prompt and rulebook versions, raw AI output, rejections, edits, approvals, cost); the PDF shows an audit reference and rulebook version for disputes. Hosted logs are temporary (next step 1).

## 3. Assumptions and trade-offs
- **Assumed:** consultants audit on a phone; standards fit rules with low/medium/high levels; brands, not the AI, set deadlines; a consultant is accountable for every finding; written descriptions stand in for photos.
- **Traded:** consistency over flexibility (form, not chat); testability over autonomy (two calls, no agent); repeatable eval checks over an AI judge; a 24-hour review cache despite Google's terms.

## 4. Results
- **What the franchisee reads (real output):** "…the men's restroom floor had visible buildup along the edges across the whole floor." Action: "Deep clean the men's restroom floor, including the edges and corners … Add edge and corner cleaning to the restroom cleaning checklist." Due in 7 days (CC-01; E3, E5, E16). Blame-free; the AI's reasoning stays internal.
- **Measured end to end with real calls:** a full Wolf Creek visit costs ~$0.04 and ~18–22 s of model time, with ~4.4k prompt tokens cached per call.
- **Eval: 12/12 passed, 100% consistent** in 3 runs, across all categories and risky cases (vague, fabrication, safety, review-only, injection), for outcome, tone, honesty, and brand isolation.
- **Real reviews:** 5 returned (all 4–5★), 4 from the last 90 days. The AI flagged the two 4★ ones with complaints: "never have any food at the turn" supports the snack-bar finding, and warm drinks and tee markers became topics to check. A ≤ 3★ filter would have found none.
- **Tone check:** I read three full reports and scored them 1–5 for clarity, respect, and usefulness: respect 5 on all three; the two 4s traced to the input.

## 5. How I used AI tools
Claude Code wrote nearly all the code, prompts, and eval from my written plan, in small steps I verified by running them. Review passes covered reuse, simplicity, efficiency, and root causes; a before-and-after snapshot proved a large refactor changed nothing. It caught two plan flaws: forced tool use, which this model rejects (so I used schema-based output), and a Dockerfile that would have shipped the API keys. I made the judgment calls (rules, tier policy, no invented reviews) and reviewed every eval failure before anything changed. Details: docs/DEV_LOG.md.

## 6. Next steps before a real location (in priority order)
1. **Trust:** per-brand CI evals, login and saved audits, disputes, injection defense, monitoring.
2. **Pilot, measured against today:** time per audit, consultant edit and reject rates, disputes.
3. **Scale:** one brand's locations first (a shared rulebook keeps the cache warm), then other brands, isolated by row-level security or a database per brand, with no cross-brand data sharing.
4. **Chat and photos:** chat beside the form; photos via vision, always confirmed by the consultant.
5. **Cost and signal:** Haiku 5.5 if evals hold; Business Profile API, Yelp, Reddit, within their terms.
