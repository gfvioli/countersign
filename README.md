# repo-skeleton

Evergreen AI-agent workflow skeleton (`AGENTS.md`, `CLAUDE.md`, 3-tier docs/ADR/session templates, local `.githooks`, GitHub ADR auto-acceptance, and multi-harness fail-closed guardrails for **Antigravity**, **Claude Code**, and **pi**).

> Note: `.gitattributes` marks `README.md`, `.gitattributes`, and `scripts/git-scaffold` as `export-ignore`, so importing this skeleton via `git archive` copies **only** the clean target-repository files without overwriting your project's `README.md`.

---

## 1. Importing into a new or existing repo (no shared git history)

### Option A — One-command `git scaffold` (installed in `~/.local/bin`)

Global Git subcommands symlinked into `~/.local/bin`:

```sh
ln -sf ~/code/mine/repo-skeleton/scripts/git-scaffold      ~/.local/bin/git-scaffold
ln -sf ~/code/mine/repo-skeleton/scripts/git-agent         ~/.local/bin/git-agent
ln -sf ~/code/mine/repo-skeleton/scripts/git-agent-commit  ~/.local/bin/git-agent-commit
ln -sf ~/code/mine/repo-skeleton/scripts/git-agent-push    ~/.local/bin/git-agent-push
ln -sf ~/code/mine/repo-skeleton/scripts/git-setup-signing ~/.local/bin/git-setup-signing
```

- `git scaffold [--force]` — imports/updates workflow files in any new or existing repo and enables `.githooks`.
- `git agent <commit|rebase|cherry-pick|revert|merge|pull|am> ...` — runs any commit-creating git command with committer `gfvioli-piagent[bot]`. Signing is disabled, signing programs are replaced by `false` and `SSH_AUTH_SOCK=""`, so it never prompts you or touches your SSH key. `git agent-commit -m "..."` is an alias for `git agent commit`.
- `git agent-push [--force-with-lease]` — pushes feature-branch bot commits via GitHub's Git Database API using `gh-app-token`, so **GitHub cryptographically signs every commit on behalf of `gfvioli-piagent[bot]` (`Verified`)** with zero prompts to you.
- `git setup-signing` — interactive human-only setup that generates a passphrase-protected `~/.ssh/id_ed25519_signing` key, updates `~/.ssh/allowed_signers`, and enables SSH signing in `~/.gitconfig.local`.

### Option B — Pure Git commands (what `git scaffold` does under the hood)

1. **`git archive` (pure file export, zero commit history, zero remotes):**
   ```sh
   git -C ~/code/mine/repo-skeleton archive HEAD | tar -x --skip-old-files
   ./scripts/install-hooks.sh
   ```
2. **`git merge --squash --allow-unrelated-histories` (useful when syncing upstream skeleton improvements into an already-customized repo with 3-way merge conflict resolution, still without keeping skeleton history):**
   ```sh
   git fetch ~/code/mine/repo-skeleton main
   git merge --squash --allow-unrelated-histories FETCH_HEAD
   ```

### Option C — Auto-apply on `git init` inside `~/code/mine/*`

Git's native `init.templateDir` only copies files into `.git/` (not the working tree) and runs on `git clone` of third-party repos too. To make literal `git init` auto-populate your skeleton **only** inside `~/code/mine/*` (never polluting `~/code/ext/*`), add this wrapper to `~/.zshrc`:

```zsh
git() {
  command git "$@"
  local rc=$?
  if (( rc == 0 )) && [[ "${1:-}" == "init" && "$PWD/" == "$HOME/code/mine/"* && "$PWD" != "$HOME/code/mine/repo-skeleton" ]]; then
    command git -C "$HOME/code/mine/repo-skeleton" archive HEAD | tar -x --skip-old-files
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
| `tools/guardrails/workflow.py` + `.agents/` + `.claude/` + `.pi/` | Fail-closed harness hooks blocking `gh pr merge`, direct `git push origin main`, package publishing, `gh run cancel`, `--no-verify`, manual ADR acceptance, and reading `~/.config/gfvioli-piagent/`. |
| `scripts/check.sh` | Canonical local verification entrypoint before pushing to CI. |
| `scripts/bootstrap-github.sh` | Idempotently syncs standard GitHub labels (`decision`, `P1`–`P3`, `size: S/M/L`). |
