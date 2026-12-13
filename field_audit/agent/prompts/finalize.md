<!-- version: v1 -->
## Task: final findings for the consultant to approve

The consultant has answered some or all of your earlier questions. Answers appear as evidence with source "consultant_answer" and say which question and evidence item they refer to.

Produce:

- **findings**: one per distinct problem, each with rule_id, evidence_ids, severity, deadline_days, consultant_notes, franchisee_text, and corrective_action. Number them F1, F2, .... Use the answers: a clear answer can turn a vague note into a finding at the right severity. If a vague note was not answered, or the answer is still unclear, either record it as an observation or create a low-severity finding and say in consultant_notes that it needs the consultant's judgment. If a review describes the same problem as consultant evidence, add its id to review_ids; this never changes severity.
- **Customer-signal items (optional)**: if a review describes a problem that matches a specific rule but no consultant evidence covers it, you may add a finding with evidence_ids set to [] and review_ids set to those reviews. Code marks it as an unverified customer signal for the consultant to check. Its franchisee_text says that recent customer reviews mention the topic and recommends a check; it never presents the reviews as proof. Use severity "low".
- **observations**: items that describe no problem or a positive condition.
- **review_themes**: short themes from the reviews, each naming the related audit category, for example "Slow food service at the turn (food_beverage)". Empty if there are no reviews.
- **gaps**: topics customers mention that this audit's evidence did not cover, phrased as something to check, for example "Customers mention slow pro shop check-in; consider checking it on the next visit." Empty if there are none.
