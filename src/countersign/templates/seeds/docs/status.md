# Project Status and Roadmap

**Start here**, then read [AGENTS.md](../AGENTS.md) (standing operational rules) and the **`## Handover`** section of the latest log in [docs/sessions/](sessions/README.md).

Keep this file **under 100 lines** as an accurate snapshot of `main`. Historical diaries belong in [docs/sessions/](sessions/README.md); backlog items belong in GitHub Issues.

---

## 1. Current State (`main`)

<!-- SKELETON: Replace with a 2-sentence overview and component table for this repository. -->
`<PROJECT_NAME>` is <concise description of what runs on `main` today>.

| Area | State on `main` | Reference |
| --- | --- | --- |
| Core | <!-- SKELETON: current status --> | [docs/design/](design/README.md) |
| Interfaces / CLI / API | <!-- SKELETON: current status --> | |
| Packaging & CI | Local `./scripts/check.sh`, DCO + signed commits, automated ADR acceptance | [AGENTS.md](../AGENTS.md) |

---

## 2. Key Architectural Decisions

Full index and 3-tier revision rules: **[docs/adr/README.md](adr/README.md)**.

<!-- SKELETON: Bullet 3–6 load-bearing invariants enforced across the codebase. -->
- **Human-gated merges & releases:** Agents propose PRs via the GitHub App token; only human maintainers approve, merge, or publish.
- **Cost & runner discipline:** Verify locally with `./scripts/check.sh` before pushing; ask before incurring cloud or paid API spend.

---

## 3. Milestones & Active Backlog

The backlog lives exclusively in **GitHub Issues** (labels: `P1`–`P3`, `size: S/M/L`, `area: …`, `decision`):

| Milestone | Focus | Key Remaining Items |
| --- | --- | --- |
| **`v0.1`** | <!-- SKELETON: release thesis --> | <!-- SKELETON: issue links --> |
| **`v0.2`** | <!-- SKELETON: next milestone focus --> | <!-- SKELETON: issue links --> |
