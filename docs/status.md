# Project Status and Roadmap

**Start here**, then read [AGENTS.md](../AGENTS.md) (standing operational rules) and the **`## Handover`** section of the latest log in [docs/sessions/](sessions/README.md).

Keep this file **under 100 lines** as an accurate snapshot of `main`. Historical diaries belong in [docs/sessions/](sessions/README.md); backlog items belong in GitHub Issues.

---

## 1. Current State (`main`)

countersign makes AI-agent work on GitHub repositories verifiable and human-countersigned. Agents commit as their own GitHub App bot (`Verified`), only humans approve and merge, and a fail-closed guard keeps agents inside the rules. It ships as a `uv tool` (`uv tool install git+https://github.com/gfvioli/countersign`).

| Area | State on `main` | Reference |
| --- | --- | --- |
| Guard (L1) | `countersign guard`: credentials (R15), `gh` only with the agent token (R16), no approvals (R19), human-only commands, self-protection (R11) incl. `.countersign.toml`, `extra_engines` dispatch, and `locked_paths` under their own overridable rule. countersign's adapters call the *installed* guard. | [design 0004](design/0004-enforcement-layers.md) |
| Identities | `identity add human|agent`, `scope`, `grant`, `rotate-key`, `remove`, `import`, `list`; `token`, `exec`; `doctor` | [design 0002](design/0002-identities-and-credentials.md) |
| Presence | Passphrase-signed proofs against the trust anchor for every human-only command | [design 0005](design/0005-human-presence-and-overrides.md) |
| Commits & push | `git agent` (resolver, no fallback, linear branches) and `git agent-push` (GitHub-signed, exact bot authorship, fork-aware `--base`). Both refuse changes to protected paths, except the exact output of `countersign update` | [AGENTS.md §5](../AGENTS.md) |
| CI policy (L3) | Engine merged (`countersign.policy`: R1, R3, R4, R12); the workflow and drift check (R11) are in review (#62) | [design 0004](design/0004-enforcement-layers.md) |
| Distribution | `adopt`, `update`, `status`, `eject`; countersign adopts itself. `update --open-pr` awaits a decision (#54) | [design 0003](design/0003-distribution-and-updates.md) |
| Releases | release-please, run by a dedicated App, keeps a release PR open; a human merging it tags and releases. #61 is `0.1.0` | [releasing](guides/releasing.md) |
| Packaging & CI | `./scripts/check.sh` (unit tests, the guard on Python 3.9, packaged install tests, ruff, actionlint); `ci / check` on every PR | [AGENTS.md §6](../AGENTS.md) |

---

## 2. Key Architectural Decisions

Full index and 3-tier revision rules: **[docs/adr/README.md](adr/README.md)**.

- **One GitHub App per agent identity; every commit verified** (ADR 0001). Agents propose; humans approve and merge.
- **Many verified commits per PR, squash-only merges by humans** (ADR 0002). ADR PRs need two approvals.
- **`uv tool` package; repositories carry managed files pinned by `.countersign.toml` and updated by PR** (ADR 0003).
- **GitHub-side checks are authoritative; the local guard and hooks fail closed as early feedback** (ADR 0004).
- **Human-only actions need a passphrase-signed presence proof; overrides are signed and expiring** (ADR 0005).

---

## 3. Milestones & Active Backlog

The backlog lives exclusively in **GitHub Issues** (labels: `P1`–`P3`, `size: S/M/L`, `area: …`, `wave: N`, `decision`):

| Milestone | Focus | Key Remaining Items |
| --- | --- | --- |
| **`v0.1`** | Distribution and GitHub-side enforcement; ledge-rs adopts | #19 (in review), #20, #4, #22, #63, #54 (decision), #18 |
| **later** | TUI and hardening | #23, #24, #25, #32 (deferred decision) |
