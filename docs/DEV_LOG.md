# Development notes

Built with Claude Code. This page covers how it was used, where AI output was wrong, and the decisions a person made.

## How AI tools were used

- **Plan first.** The design, rules, and scope were written down in a plan before any code; Claude Code then built from it in small steps.
- **AI writes, tests check.** Claude Code wrote most of the code, prompts, eval, and tests. Each step was checked by running it: offline checks with no network, the 12-case eval run three times, and real runs of the app with live calls.
- **Reviews from several angles.** Code reviews looked separately at reuse, simplicity, efficiency, and root causes, and a before-and-after snapshot proved a large cleanup changed no behavior.

## Where AI output was wrong, and how it was caught

- The original plan relied on an API feature this model rejects. Caught before any code was written; switched to schema-based structured output.
- The plan's deployment file would have copied the API keys into the container image. Caught and blocked.
- Some eval checks marked good answers as bad. The flagged text was read first, and each check was corrected, then tested to still catch real problems.
- The app's model sometimes drafted a finding from a checklist answer alone. The eval caught it, and the rule is now enforced in code.

## Where human judgment was needed

- Brand rules, severity levels, deadlines, and which rules the AI may decide alone (safety and food safety: never).
- The tier policy, and that reviews can never raise severity.
- Whether to invent demo reviews for a real business. Decided no.
- Detect negative reviews by content, not stars alone: the AI flags complaints at any rating, and code always counts 3 stars or lower.
- Keep the 24-hour reviews cache and the saved snapshot for the demo, and harden them, rather than remove them.
- Reading each eval failure before changing anything, to tell a real output problem (a word in a corrective action that broke the tone rules) from a bad heuristic (evidence quotes counted as leaks).
