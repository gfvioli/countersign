# 0004. GitHub-side checks are authoritative; local guard and hooks are fail-closed early feedback

- **Status:** Accepted (2026-12-21, gfvioli; #3)
- **Date:** 2026-12-21

## Context

Gian wants `AGENTS.md` to be enforced on everyone who works on his projects, not only on his own machine. The baseline enforces rules mostly through a local guard, loaded only by three agent harnesses, and through git hooks that each person must activate. Neither binds other contributors, other harnesses, or an agent that ignores instructions.

## Decision

1. Every rule is mapped to one or more of four layers ([design 0004](../design/0004-enforcement-layers.md)):
   - **L1** guard;
   - **L2** git hooks;
   - **L3** CI policy check;
   - **L4** GitHub rulesets and settings.

   **A rule counts as enforced only if L3 or L4 covers it.** Everything else is listed as a trust assumption.
2. **L3:** a managed workflow runs `countersign / policy` on every PR, with read-only permissions and no secrets, so fork PRs work too. It checks:
   - **provenance** (every commit verified and classified as human, agent, or human-rewritten agent; unknown bots and agents rewriting a human's commit fail);
   - DCO sign-off;
   - the Conventional Commit PR title;
   - managed-file integrity;
   - manual ADR acceptance;
   - the guard's self-tests.
3. **L4:** `countersign protect` applies:
   - signatures required on all branches;
   - a default-branch ruleset (PR required, approvals, code owners, squash only, strict required checks, no force pushes or deletion; no bypass);
   - a merge-authority ruleset that lets only maintainers update the default branch;
   - a tag ruleset that keeps release tags for maintainers;
   - the merge settings from [ADR 0002](0002-squash-merges-and-human-merge-authority.md).
4. **L1** stays fail-closed and is extended:
   - credential paths are protected through **fixed roots** that configuration cannot narrow;
   - agents must run `gh` with the agent token (`countersign exec`), because the human's `gh` login is otherwise reachable;
   - project-specific engines (such as a clean-room wall) plug in through `[guard] extra_engines`.
5. The guard is documented as a **guardrail, not a sandbox**. Deliberate evasion is caught on GitHub (L3/L4), not on the machine.

## Alternatives considered

- **Local enforcement only.** Rejected: it binds nobody who doesn't install it.
- **A hosted GitHub App service that checks PRs through webhooks.** Rejected for v0.1: it costs money and operations, and CI plus rulesets cover the same rules.
- **Running agents in a sandbox or as a separate OS user now.** Deferred: it is the strongest local isolation, but it is heavyweight across harnesses. Listed as future hardening.

## Consequences

- **Positive:**
  - Every rule that can be checked on GitHub binds everyone, including unsupported harnesses and misbehaving agents.
  - Each PR carries a readable provenance record.
- **Trade-offs / obligations:**
  - Every adopting repository needs `countersign protect` run once by a maintainer, and `countersign / policy` as a required check.
  - Each new bot needs a reviewed `accepted_bots` change.
  - Some rules (R15 credentials, R16 the human's `gh` login) remain local-only trust assumptions until agents run sandboxed.
