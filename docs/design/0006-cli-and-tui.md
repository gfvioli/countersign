# 0006: CLI and TUI

- **Status:** Draft
- **Date:** 2026-12-21
- **Modules:** `countersign.cli` (argparse), `countersign.tui` (Textual, lazily imported)

## Problem & Scope

Setting up countersign today means hand-editing files, symlinking scripts and copying IDs. That went wrong on 2026-12-21: two swapped folder names in the credentials setup. Gian wants a guided **TUI wizard**, which can later grow into a **dashboard**, and explicit command names that separate agent identities from human ones.

Every capability exists **once**, as a library function. The CLI and the TUI are two front ends on top of it, so everything the TUI does can also be scripted and tested.

## Design & Invariants

### Command tree

```
countersign                          → opens the TUI (home screen / dashboard) when on a terminal; otherwise prints help
countersign init                     → TUI wizard: human identity, first agent identity, git integration, doctor

countersign identity add human [--rotate]                      (human-only)
countersign identity add agent <name> --owner <account>        (human-only; App manifest flow)
countersign identity list [--json]
countersign identity scope add|remove <agent> <owner/*|owner/repo>   (human-only)
countersign identity grant <agent> <owner/repo>                (human-only; extends the App installation)
countersign identity rotate-key <agent>                        (human-only)
countersign identity remove <agent>                            (human-only)
countersign identity import                                    (human-only; migrate the legacy setup)

countersign token [--repo owner/repo]          → prints an installation token (agents: prefer `exec`)
countersign exec [--repo owner/repo] -- <cmd…> → runs cmd with GH_TOKEN/GITHUB_TOKEN for the resolved agent

countersign adopt [--adopt-existing|--overwrite] [--modules …]
countersign update [--branch] [--open-pr [--as-human]] [--force] [--from-source]   (--as-human, --from-source: human-only)
countersign status [--json]
countersign eject <path>

countersign protect [--plan]                   → plan: anyone; apply: human-only
countersign override <rule> [--repo …|--all-repos] --for <dur> --reason <text>   (human-only)
countersign override list | revoke <id>

countersign doctor [--identity <agent>] [--fix] [--json]
countersign presence check                     (human-only self-test)
countersign guard <check-tool|claude-hook|antigravity-hook|rules|paths>   (L1 engine; harness adapters call it)

git agent <commit|rebase|cherry-pick|revert|am|merge --ff-only|pull --rebase> …   (separate entry point: git-agent)
git agent-push [<remote>] [<branch>] [--force-with-lease] [--base <[remote/]branch>]   (separate entry point: git-agent-push)
```

- **Kinds are a required word** (`identity add agent`, `identity add human`), never a flag with a default. A typo then fails instead of creating the wrong kind of identity.
- Human-only commands run the presence proof from [0005](0005-human-presence-and-overrides.md) before doing anything (with the first-run bootstrap rule when `identity add human` or `identity import` creates the trust anchor for the first time, and a single `countersign-override` signature prompt on `override`). Read-only commands never do.
- **Exit codes:**

  | Code | Meaning |
  | --- | --- |
  | 0 | success |
  | 1 | operational error |
  | 2 | usage error |
  | 3 | policy refusal (e.g. no identity in scope, managed-file drift, missing presence) |

  `--json` gives stable, machine-readable output for `list`, `status` and `doctor`.

### TUI (Textual)

- **`init` wizard**, as a linear set of screens with back and next:
  1. Welcome and checks: git version, `gh` installed and logged in, `ssh-keygen` and `openssl` present, `python3` version on `PATH`.
  2. **Human identity:** detect or create the signing key; passphrase rules explained; register it on GitHub.
  3. **Agent identities:** "Which accounts or organizations will your agents work in?"
     - For each one: run the manifest flow (the browser opens; the screen waits for the callback);
     - pick repositories (installation page);
     - confirm the scopes.
  4. **Git integration:** the human signing include; check that `git agent` and `git agent-push` are on `PATH` (installed by `uv tool`).
  5. **Doctor:** every check, green or red with a one-line fix. An "Adopt this repository now" button appears when run inside a repository.
- **Dashboard** (after v0.1, built on the same screens):
  - identities with scopes vs. installations (0002);
  - repositories under `~/code` that have `.countersign.toml`: version, drift, doctor status;
  - active overrides and expiry countdowns;
  - recent audit log entries;
  - `protect` drift for the current repository.
- The TUI never handles secrets in its own memory:
  - passphrases go straight from the terminal to ssh-keygen, with Textual suspended;
  - App private keys go from the manifest callback straight to the `0600` file.
- **Accessibility and robustness:**
  - works over SSH and in 80×24;
  - keyboard-first;
  - `--no-tui` (or a non-terminal) falls back to plain prompts. Human-only steps still need a real terminal.

### Dependencies

Textual (MIT) is the only third-party runtime dependency, imported lazily by `countersign.tui`. `git agent`, `git agent-push`, `token`, `exec` and every vendored repository file stay standard-library only. A broken or missing TUI therefore never stops agents from committing or pushing.

## Alternatives considered

- **Click or Typer for the CLI.** Rejected for v0.1: argparse covers the tree, and it keeps the agent-path commands dependency-free.
- **A web UI dashboard.** Rejected: it needs a local server and a browser, and it is harder to use over SSH. Textual can serve the same app in a browser later if needed (`textual serve`).
- **Flags for identity kinds** (`identity add --agent`). Rejected in favor of required words (Gian, 2026-12-21: be explicit between agents and other identities).

## References / Sources

| Source | Accessed | What it informed |
| --- | --- | --- |
| [Textual](https://textual.textualize.io/) and [Textual: App guide](https://textual.textualize.io/guide/app/) | 2026-12-21 | MIT license; suspending the app for external terminal programs |
| Gian's decisions (issue #2) | 2026-12-21 | TUI wizard, a dashboard later, explicit identity kinds |
