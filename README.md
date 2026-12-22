# countersign

Evergreen AI-agent workflow skeleton (`AGENTS.md`, `CLAUDE.md`, 3-tier docs/ADR/session templates, local `.githooks`, GitHub ADR auto-acceptance, and multi-harness fail-closed guardrails for **Antigravity**, **Claude Code**, and **pi**).

> Note: `.gitattributes` marks `README.md`, `.gitattributes`, and `scripts/git-scaffold` as `export-ignore`, so importing this skeleton via `git archive` copies **only** the clean target-repository files without overwriting your project's `README.md`.

---

## Install

countersign is a Python package (3.11+, no runtime dependencies) installed as a [`uv` tool](https://docs.astral.sh/uv/concepts/tools/):

```sh
uv tool install git+https://github.com/gfvioli/countersign            # or @<tag> to pin a release
uv tool install --reinstall git+https://github.com/gfvioli/countersign@<tag>   # upgrade / switch version
```

This puts four commands on your `PATH` (`~/.local/bin` by default):

| Command | Purpose |
| --- | --- |
| `countersign` | The CLI: `identity list`, `token`, `exec`, `presence check`, `guard` so far; the rest arrive wave by wave (`docs/design/0006-cli-and-tui.md`) |
| `git-agent` (`git agent …`) | Commit, rebase, cherry-pick, revert, merge, pull or am as the agent's bot, never signing as you |
| `git-agent-commit` | Alias for `git agent commit` |
| `git-agent-push` (`git agent-push`) | Push agent commits so GitHub signs them as the bot (`Verified`) |

If you previously symlinked `scripts/git-agent*` into `~/.local/bin`, remove those links before installing (`uv tool install` will not overwrite files it does not own). The `scripts/git-agent*` files remain as source-checkout shims.

## 1. Importing into a new or existing repo (no shared git history)

### Option A — One-command `git scaffold` (installed in `~/.local/bin`)

The remaining helpers are still symlinked from a checkout until `countersign adopt` and `countersign identity add human` replace them (waves 2–3):

```sh
ln -sf <countersign checkout>/scripts/git-scaffold      ~/.local/bin/git-scaffold
ln -sf <countersign checkout>/scripts/git-setup-signing ~/.local/bin/git-setup-signing
```

- `git scaffold [--force]` — imports/updates workflow files in any new or existing repo and enables `.githooks`.
- `git agent <commit|rebase|cherry-pick|revert|merge|pull|am> ...` — runs any commit-creating git command as the agent's bot, taken from `git config agent.<owner>.name` / `agent.<owner>.email` (the owner of `origin`; it refuses to run without one). Until `countersign identity add agent` (wave 2) does it for you, set them from your GitHub App: `git config --global agent.<owner>.name '<app-slug>[bot]'` and `git config --global agent.<owner>.email '<bot-user-id>+<app-slug>[bot]@users.noreply.github.com'`. Signing is disabled, signing programs are replaced by `false` and `SSH_AUTH_SOCK=""`, so it never prompts you or touches your SSH key. `git agent-commit -m "..."` is an alias for `git agent commit`.
- `git agent-push [--force-with-lease]` — pushes feature-branch bot commits via GitHub's Git Database API using `gh-app-token`, so **GitHub cryptographically signs every commit on behalf of the agent's App bot (`Verified`)** with zero prompts to you.
- `git setup-signing` — interactive human-only setup that generates a passphrase-protected `~/.ssh/id_ed25519_signing` key, updates `~/.ssh/allowed_signers`, and enables SSH signing in `~/.gitconfig.local`.

### Option B — Pure Git commands (what `git scaffold` does under the hood)

1. **`git archive` (pure file export, zero commit history, zero remotes):**
   ```sh
   git -C ~/code/mine/countersign archive HEAD | tar -x --skip-old-files
   ./scripts/install-hooks.sh
   ```
2. **`git merge --squash --allow-unrelated-histories` (useful when syncing upstream skeleton improvements into an already-customized repo with 3-way merge conflict resolution, still without keeping skeleton history):**
   ```sh
   git fetch ~/code/mine/countersign main
   git merge --squash --allow-unrelated-histories FETCH_HEAD
   ```

### Option C — Auto-apply on `git init` inside `~/code/mine/*`

Git's native `init.templateDir` only copies files into `.git/` (not the working tree) and runs on `git clone` of third-party repos too. To make literal `git init` auto-populate your skeleton **only** inside `~/code/mine/*` (never polluting `~/code/ext/*`), add this wrapper to `~/.zshrc`:

```zsh
git() {
  command git "$@"
  local rc=$?
  if (( rc == 0 )) && [[ "${1:-}" == "init" && "$PWD/" == "$HOME/code/mine/"* && "$PWD" != "$HOME/code/mine/countersign" ]]; then
    command git -C "$HOME/code/mine/countersign" archive HEAD | tar -x --skip-old-files
    [[ -x ./scripts/install-hooks.sh ]] && ./scripts/install-hooks.sh
  fi
  return $rc
}
```

---

## 2. What gets installed into target repositories

| Path | Role |
| --- | --- |
| `AGENTS.md` + `CLAUDE.md` | Single source of truth for operational rules, Architect/Implementer gates, issue/wave discipline, DCO + signed commits, bot PR protocol, and `<!-- SKELETON: ... -->` project slots (`CLAUDE.md` imports `@AGENTS.md`). |
| `docs/status.md` | Concise (<100-line) live snapshot of `main` and milestone pointers. |
| `docs/adr/` + `.github/workflows/adr-accept.yml` + `tools/adr/` | 3-tier ADR governance (`Proposed` → signed GraphQL `Accepted` commit upon human PR approval). |
| `docs/design/` | Living subsystem design notes (`TEMPLATE.md`). |
| `docs/sessions/` | Session logs with mandatory `## Handover` section for cross-session / cross-model continuity. |
| `.githooks/` + `scripts/install-hooks.sh` | `commit-msg` (enforces DCO `Signed-off-by:` + Conventional Commits) and `pre-push` (blocks direct pushes to `main` after initial push and checks commit signatures). |
| `tools/countersign/guard.py` (`countersign guard`) + `.agents/` + `.claude/` + `.pi/` | Fail-closed harness hooks blocking merges and approvals by agents, direct pushes to `main`, `gh` with the human's login, package publishing, `gh run cancel`, `--no-verify`, human-only `countersign` commands, manual ADR acceptance, credential access, and edits to the live guard. `countersign guard rules` and `countersign guard paths` list what is enforced. |
| `scripts/check.sh` | Canonical local verification entrypoint before pushing to CI. |
| `scripts/bootstrap-github.sh` | Idempotently syncs standard GitHub labels (`decision`, `P1`–`P3`, `size: S/M/L`). |
