# Architecture Decision Records

**ADRs vs. design notes.** An ADR records **one cross-cutting decision as it was made**: the context at the time, the choice, the alternatives rejected, and the consequences. Its original body is immutable once accepted. A [design note](../design/README.md) describes **how a subsystem works today** and is kept up to date as mechanics evolve.

## Revisiting an accepted decision (3-tier rule)

Never overwrite an accepted ADR's body or reset its `Accepted (...)` status back to `Proposed` (doing so erases when the original invariant took effect):

1. **Implementation evolution** *(the decision holds; only mechanics change)*: update the living [design note](../design/README.md) (`docs/design/NNNN-*.md`), not `docs/adr/`.
2. **Tightening / clarification** *(same choice, pinning an edge case or invariant)*: keep the accepted ADR's original text and status untouched, and append `## Amendment (YYYY-MM-DD, Proposed): <short title>` at the bottom. On approval, automation turns `Proposed` into `approver; #PR`.
3. **Reversal or new cross-cutting commitment** *(overturning a choice, or introducing a major new contract)*: write a new ADR `NNNN+1` (`- **Status:** Proposed`), adding `- **Supersedes:** [MMMM](MMMM-old.md)` when it replaces an earlier ADR. On approval, automation marks `NNNN+1` `Accepted` and updates `MMMM` (and its row below) to `Superseded by [NNNN+1](...)`.

## Numbering and automated acceptance

One file per decision: `NNNN-short-title.md` (copy [`0000-template.md`](0000-template.md)), numbered sequentially (`0001`, `0002`, …) and never renumbered. Status is one of **Proposed**, **Accepted**, **Superseded by NNNN**, or **Rejected**.

Write new ADRs as `- **Status:** Proposed`, with a matching `Proposed` row in the table below. **Never mark them accepted by hand:** when an approver (repository variable `ADR_APPROVERS`, comma-separated logins, no default) approves the pull request, [`.github/workflows/adr-accept.yml`](../../.github/workflows/adr-accept.yml) changes `Proposed` to `Accepted (date, approver; #PR)`, updates this table, and creates a GitHub-signed commit via GraphQL on the PR branch. That commit dismisses the approval, so an ADR pull request needs **two approvals**: approve, wait for the status commit, approve again, then merge.

| # | Decision | Status |
| --- | --- | --- |
| [0001](0001-agent-github-app-identities.md) | Every agent acts under its own GitHub App identity; every commit is verified | Accepted |
| [0002](0002-squash-merges-and-human-merge-authority.md) | PRs carry many verified commits; the default branch takes squash merges by humans only | Accepted |
| [0003](0003-distribution-and-managed-files.md) | countersign ships as a `uv tool`; repositories carry managed files pinned to a version and updated by PR | Accepted |
| [0004](0004-layered-enforcement.md) | GitHub-side checks are authoritative; local guard and hooks are fail-closed early feedback | Accepted |
| [0005](0005-human-presence-proofs.md) | Human-only actions require a presence proof from the human's signing key; guard overrides are signed, scoped and expiring | Accepted |
