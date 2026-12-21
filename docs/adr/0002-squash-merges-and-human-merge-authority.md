# 0002. PRs carry many verified commits; the default branch takes squash merges by humans only

- **Status:** Accepted (2026-12-21, gfvioli; #3)
- **Date:** 2026-12-21

## Context

Agents propose and humans countersign. The default branch is where that countersignature becomes durable. The rule that only humans merge currently relies on instructions and a local guard. GitHub doesn't enforce it, and repository settings still allow merge commits: countersign's own first PR landed as one.

Gian decided (issue #2) that PRs may contain multiple commits, and that merges into `main` are squash commits.

## Decision

1. **PR branches** may carry any number of commits. Each must be verified and attributable ([ADR 0001](0001-agent-github-app-identities.md)). The CI policy check publishes a per-commit provenance summary on every PR.
2. **The default branch** accepts changes only through PRs, **squash-merged**:
   - the squash subject is the PR title, which must be a Conventional Commit;
   - the squash body is the PR description;
   - merge commits and rebase merges are disabled in settings, and the ruleset's allowed merge method is `squash`.
3. **Agents open PRs; only humans approve and merge.** At least one approval is required, stale approvals are dismissed, and the latest push must be approved by someone other than its pusher. **A code owner must approve every path**, and CODEOWNERS lists only human maintainers, so a bot's approval can never satisfy the rule. A "restrict updates" ruleset lets only maintainers update the default branch, so an App token cannot merge even with `contents: write`. This is subject to black-box verification ([design 0004](../design/0004-enforcement-layers.md), R7).
4. These settings are applied and kept in sync by **`countersign protect`**, a human-only command, from `.countersign.toml`.

## Alternatives considered

- **Merge commits** (preserving PR commits on `main`). Rejected: it produces a noisy history, and countersign's managed-file updates would then also merge history around ([ADR 0003](0003-distribution-and-managed-files.md)).
- **Rebase merges.** Rejected: GitHub rewrites the commits, so the per-commit verification on `main` no longer matches the reviewed PR commits.
- **Linear-history rule only.** Rejected as insufficient on its own: it still allows rebase merges.

## Consequences

- **Positive:**
  - `main` has one GitHub-signed commit per reviewed PR.
  - Fine-grained provenance stays on the PR.
  - Merge authority is enforced by GitHub, not by trusting the agent.
- **Trade-offs / obligations:**
  - PR titles matter, because they become history.
  - Updating managed files arrives as its own PR ([ADR 0003](0003-distribution-and-managed-files.md)).
  - On a single-maintainer repository, **agent PRs need only the maintainer's approval**: the bot opened them and the bot pushed them. The maintainer needs the "pull request" bypass mode only when they **opened the PR themselves** (GitHub never lets authors approve their own PRs), or **made the latest push** to it (the most recent push must be approved by someone other than its pusher). The bypass is not needed again once the agent pushes after them.
  - If black-box verification shows that "restrict updates" does not stop App merges, R7 falls back to the guard and becomes a documented trust assumption, through an amendment to this ADR.
