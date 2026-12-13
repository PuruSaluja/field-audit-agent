# Development notes

Built with Claude Code. The decisions below were made by a person, not the AI tool.

## Where human judgment was needed

- Brand rules, severity levels, deadlines, and which rules the AI may decide alone (safety and food safety: never).
- The tier policy, and that reviews can never raise severity.
- Whether to invent demo reviews for a real business. Decided no.
- Detect negative reviews by content, not stars alone: the AI flags complaints at any rating, and code always counts 3 stars or lower.
- Keep the 24-hour reviews cache and the saved snapshot for the demo, and harden them, rather than remove them.
- Reading each eval failure before changing anything, to tell a real output problem (the "clearly" wording) from a bad heuristic (evidence quotes counted as leaks).
