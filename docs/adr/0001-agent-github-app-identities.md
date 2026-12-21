# 0001. Every agent acts under its own GitHub App identity; every commit is verified

- **Status:** Proposed
- **Date:** 2026-12-21

## Context

countersign exists so that anyone can tell, for every change, **whether a human or an agent made it, and which one**. The baseline commits agent work under a bot identity, but it hard-codes one person's App. Before that, agents committed on that person's behalf with a passwordless signing key registered to their account, which made agent work indistinguishable from the human's.

Gian decided (issue #2) that **every contributor must use a GitHub App for their agents**, and that commits must be verified at all times.

## Decision

1. **One GitHub App per agent identity**, owned by the account or organization the agents work in. It is private by default, and has least-privilege permissions without `administration` ([design 0002](../design/0002-identities-and-credentials.md)).
2. **Agent commits** reach GitHub only through `git agent-push`. It recreates them through the API with the App's installation token, with no custom author or committer, so **GitHub signs them for the App** and reports them `Verified`. Locally, agents create commits only through `git agent …`, as the bot, with signing disabled.
3. **Human commits** are signed with the human's own passphrase-protected SSH key, registered on GitHub as a signing key.
4. **Agents never hold or use human credentials:** signing key, ssh-agent, `gh` login, personal access tokens.
5. **Identities come from configuration only.** No code path falls back to a specific person's name, email, App, path or approver. Each repository resolves to exactly one agent identity through explicit **scopes** (`owner/*` or `owner/repo`). Zero or several matches are errors.
6. Installation tokens are **scoped to the single target repository** they are minted for.

## Alternatives considered

- **Agents sign with a key registered to the human's account.** Rejected: agent work then looks like the human's, which defeats the point.
- **Fine-grained personal access tokens for agents.** Rejected: commits and API actions are attributed to the human.
- **One shared bot for all contributors.** Rejected: there is no per-contributor attribution, and contributors would need someone else's credentials.
- **Unsigned agent commits on PR branches, relying on GitHub signing the squash commit.** Rejected by Gian: the per-commit record of who did what would be lost.

## Consequences

- **Positive:**
  - Every commit on a PR branch names its actor, and GitHub verifies it.
  - Provenance survives squash merges through the PR's commit list.
  - Each identity has a small blast radius: one App, repository-scoped short-lived tokens, and no admin rights.
- **Trade-offs / obligations:**
  - Every contributor creates and installs at least one App. `countersign identity add agent` must make that a guided, few-click flow.
  - A private App installs only on its owner's account, so **external contributors' agents work from forks**, and their humans open the PRs.
  - Repositories must list the bots they accept ([ADR 0004](0004-layered-enforcement.md)).
  - All code must treat missing configuration as an error, never as a default.
