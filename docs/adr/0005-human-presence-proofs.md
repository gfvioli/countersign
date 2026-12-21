# 0005. Human-only actions require a presence proof from the human's signing key; guard overrides are signed, scoped and expiring

- **Status:** Accepted (2026-12-21, gfvioli; #3)
- **Date:** 2026-12-21

## Context

Some countersign actions must only ever be taken by a human:
- applying rulesets;
- creating or extending agent identities;
- relaxing a guard rule.

Agents run in the human's shell environment, so confirmation prompts, flags and environment switches are all things an agent can produce. On 2026-12-21 Gian asked to "temporarily disable the guard". There is no safe way to do that today.

## Decision

1. Commands are classified **human-only** or not ([design 0005](../design/0005-human-presence-and-overrides.md), [0006](../design/0006-cli-and-tui.md)). The guard blocks agents from running human-only commands, and the commands themselves refuse to run without a **presence proof**.
2. **A presence proof** is a fresh `ssh-keygen -Y sign` signature, namespace `countersign-presence`, over a challenge that describes the action:
   - It uses the human's **passphrase-protected** signing key.
   - It is typed at a real terminal, with ssh-agent and askpass bypassed.
   - It is verified against a trust anchor stored under the protected credentials root.
   - Keys without a passphrase are refused.
3. **Guard overrides** replace any "disable the guard" switch. They are signed with the same key, limited to one rule and one repository (or explicitly all repositories), at most 8 hours long, recorded in the audit log, and revocable by anyone.
   - Credential protection and the human-only command rule are **never** overridable.
   - Overrides affect only the local guard, never the GitHub-side layers.

## Alternatives considered

- **`[y/N]` prompts or `--yes`.** Rejected: an agent can produce either.
- **A terminal check alone.** Rejected: pseudo-terminals are easy to allocate.
- **Browser re-authentication** (GitHub device flow). Rejected as the main mechanism: people click through out of habit, it needs network access, and it proves a browser session rather than possession of the key.
- **sudo or polkit.** Rejected: not portable, sudo's credential caching lets agents piggy-back, and countersign would need root.
- **An environment variable or file as a guard kill switch.** Rejected: an agent can set either.

## Consequences

- **Positive:**
  - The key that makes commits `Verified` as the human also proves "the human approved this action". No new secret is needed.
  - Hardware-backed keys (`ed25519-sk`) work unchanged.
  - Overrides give Gian a way to unblock work without weakening the guard for everyone or for good.
- **Trade-offs / obligations:**
  - Human-only actions need an interactive terminal and the passphrase, so they can't be fully scripted (by design).
  - Losing the signing key requires re-onboarding the human identity.
  - The local audit log is a record for the human, not tamper-proof evidence. The tamper-proof record is the PR provenance on GitHub.
