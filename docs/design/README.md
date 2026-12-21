# Living Design Notes

A design note describes **how a subsystem works today**: data structures, algorithms, resource bounds, failure modes, and concurrency. Unlike [ADRs](../adr/README.md), design notes are living documents updated alongside the code.

Copy [`TEMPLATE.md`](TEMPLATE.md) to `NNNN-short-title.md` before coding non-trivial behavior.

| # | Subsystem / Topic | Status |
| --- | --- | --- |
| [0001](0001-overview-and-trust-model.md) | Overview, actors, invariants, implementation waves | Draft |
| [0002](0002-identities-and-credentials.md) | Human and agent identities, scopes, tokens, credentials | Draft |
| [0003](0003-distribution-and-updates.md) | `uv tool` package, managed files, `adopt` / `update` | Draft |
| [0004](0004-enforcement-layers.md) | Guard, git hooks, CI policy check, GitHub rulesets: rule catalog | Draft |
| [0005](0005-human-presence-and-overrides.md) | Human-only actions, presence proofs, signed overrides | Draft |
| [0006](0006-cli-and-tui.md) | Command tree, TUI wizard, dashboard | Draft |
