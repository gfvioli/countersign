# 0003: Distribution, adoption and updates

- **Status:** Draft
- **Date:** 2026-12-21
- **Modules:** `pyproject.toml`, `countersign.repo` (`adopt`, `update`, `status`), `src/countersign/templates/`

## Problem & Scope

countersign has two halves:
- **Per machine:** a tool every contributor installs, which holds identities and runs the CLI and TUI.
- **Per repository:** a set of files every adopting repository carries (guard engine, hooks, harness adapters, CI policy, ADR automation, the rules block in `AGENTS.md`).

When countersign changes, adopting repositories must receive the change as a normal, reviewable, squash-merged PR. Repository-specific rules, such as ledge-rs's clean-room wall, must survive. Today, `git scaffold` copies files once with `git archive` and there is no update path.

Out of scope: publishing to PyPI (Gian has not decided to; git installs are enough), and automatic scheduled update PRs (possible later).

## Design & Invariants

### The tool

- A Python package (`requires-python >= 3.11`, for `tomllib`) in a `src/` layout. Commands:
  - `countersign`: CLI and TUI;
  - `git-agent`, plus the `git-agent-commit` alias;
  - `git-agent-push`.
- Install and upgrade:
  ```sh
  uv tool install git+https://github.com/gfvioli/countersign@v0.1.0
  uv tool install git+https://github.com/gfvioli/countersign@v0.2.0   # re-install at a new tag to upgrade
  ```
- Dependencies:
  - Core modules (identity, tokens, guard, update) use **only the standard library** (shelling out to host `git`, `ssh-keygen`, `openssl`, and `gh` where noted in [0002](0002-identities-and-credentials.md) and [0005](0005-human-presence-and-overrides.md)).
  - Because GUI agent harnesses may invoke vendored `python3 tools/countersign/guard.py` with a system `python3` older than 3.11 on non-interactive `PATH` (for example Xcode's `/usr/bin/python3` 3.9 on macOS, which has no `tomllib`), vendored `guard.py` includes a minimal flat-TOML fallback when `sys.version_info < (3, 11)` so the fail-closed guard never bricks a session, and `doctor` checks the `python3` version on `PATH`.
  - The TUI uses **Textual** (MIT), imported lazily, so a broken TUI never blocks `git agent` or `token`.
  - The CLI uses `argparse`.
- Releases are human-cut tags `vMAJOR.MINOR.PATCH` with a changelog.
  - A change to managed files that breaks a repository's custom setup is a **major** bump.
  - New rules and fixes are minor or patch bumps.

### Repository files, by ownership

| Class | Examples | `adopt` | `update` |
| --- | --- | --- | --- |
| **Managed** (countersign owns them entirely) | `tools/countersign/` (guard engine, CI policy check, ADR accept), `.githooks/*`, `.pi/extensions/countersign.ts`, `.github/workflows/countersign.yml`, `adr-accept.yml`, `docs/adr/0000-template.md` | Written | Replaced if unchanged since the last install. If locally modified: **stop and report** (or `--force`, or `countersign eject <path>`) |
| **Managed block** (countersign owns a delimited region) | `AGENTS.md` (core rules), `.github/CODEOWNERS` (default `*` human-maintainers rule for R6/R19), `CONTRIBUTING.md` (contributor setup, #22), `.gitignore` (the local handover file) | Block inserted, creating the file if needed | Only the block is rewritten; the rest of the file belongs to the project |
| **Managed entries** (structured files without comments) | `.claude/settings.json`, `.agents/hooks.json` | countersign's single hook entry merged in | Only the hook entry whose command invokes `tools/countersign/guard.py` (or the `"countersign"` hook group) is replaced—no custom unknown JSON keys are added, keeping strict harness schemas valid; other user hooks are preserved |
| **Seeded** (created once, then the project's) | `docs/status.md`, `docs/design/TEMPLATE.md`, `CLAUDE.md`, PR template | Created if missing | Never touched |

Block markers in Markdown:
```markdown
<!-- countersign:begin core-rules (managed: edit .countersign.toml or upstream, not here) -->
…
<!-- countersign:end core-rules -->
```

Managed content can contain variables from `.countersign.toml`: `@@{project_name}`, `@@{default_branch}`, `@@{maintainers_csv}`, `@@{codeowners}`, `@@{countersign_url}` and `@@{countersign_version}`. These are rendered with `string.Template` using the `@@` delimiter, because `$` is everywhere in the shell and GitHub Actions content the templates hold. There is no logic and no loops, and an unknown variable is an error.

**Templates in the package** (`src/countersign/templates/`, manifest in `countersign.templating.MANIFEST`):
- `managed/<path>`: whole files. Harness adapters that differ by guard engine have one variant per engine (`countersign.vendored.ts`, `countersign.installed.ts`).
- `blocks/<file>/<id>`: block bodies. `seeds/<file>` is the whole file written when it doesn't exist yet, with `@@{block:<id>}` where the block goes. `AGENTS.md` sections 1–6 are the `core-rules` block; the introduction and sections 7–8 are the project's.
- `entries/<harness>.<engine>.json`: the one hook entry countersign owns in `.claude/settings.json` (an item of `hooks.PreToolUse`, recognized by its command calling the guard) or `.agents/hooks.json` (the `countersign` group).
- `seeds/<path>`: seeded files.
- The vendored guard and the ADR script are the package's own modules (`countersign/guard.py`, `countersign/accept.py`), copied verbatim to `tools/countersign/`, so they are never duplicated in `templates/`.
- Modules: `core`, `adr`, `harness:claude`, `harness:pi`, `harness:antigravity` (the CI policy module arrives with #19).

**Why "managed means managed", without 3-way merges:** a managed file that was edited locally is drift. Either the change belongs upstream (open a countersign PR), or it belongs in configuration (`.countersign.toml`), or the project takes ownership (`eject`). Refusing to update a modified managed file removes the need for older template versions or a merge engine, and keeps every repository on a well-defined version.

### `.countersign.toml` (committed)

```toml
countersign = "0.1.0"                      # version the managed files were installed from
modules = ["core", "adr", "ci", "harness:claude", "harness:pi", "harness:antigravity"]
ejected = []                               # managed paths explicitly owned by the project (`countersign eject`)

[project]
name = "widgets"
default_branch = "main"
maintainers = ["alice"]                    # merge authority, CODEOWNERS, ADR approvers

[agents]
accepted_bots = ["alice-agent[bot]"]       # agent authors the CI policy accepts on PRs (0004)

[guard]
engine = "vendored"                       # "installed" only for countersign itself (0004, "R11: which guard is live")
extra_engines = ["tools/clean-room/wall.py"]   # project engines dispatched by tools/countersign/guard.py
extra_protected_paths = []                 # repo-specific paths agents must never read or write (e.g. ".env")
locked_paths = []                          # repo paths agents write only under a signed override (e.g. "CLEAN_ROOM.md", ".github/CODEOWNERS")

[protect]
required_checks = []                       # project CI checks required alongside "countersign / policy" (0004)
```

`.countersign.toml` itself is write-protected for agents (it names the engines and locked paths, so editing it could disable them); changes go through a human and the CI R11 check. `extra_engines` generalizes what ledge-rs does by hand today. Rather than templating N separate hooks into `.claude/settings.json`, `.agents/hooks.json`, and `.pi/extensions/countersign.ts` (which would force every project engine to speak three harness protocols), the three harness adapters stay static and call `tools/countersign/guard.py` once. `guard.py` reads `.countersign.toml` and dispatches normalized `{"tool": ..., "input": ...}` JSON to every engine in `[guard] extra_engines` (`check-tool` protocol: exit `0` allow, non-zero block, fail-closed on missing or crashing engines).

`engine` selects which adapter variant `adopt`/`update` render: `vendored` (every adopting repository) calls `python3 tools/countersign/guard.py`; `installed` calls `countersign guard`, so the in-repository guard is source rather than the live guard. Only countersign itself uses `installed` ([0004](0004-enforcement-layers.md), "R11: which guard is live").

Recording `ejected` paths in `.countersign.toml` (rather than only inside generated `.countersign.lock`) makes taking ownership of a managed file an explicit, reviewable policy change that `update` never overwrites.

### `.countersign.lock` (committed, generated)

It records the installed version and one entry per non-ejected managed file, block or hook entry: path, kind, block id, and the SHA-256 of the content countersign owns (the whole file, the block body, or the hook entry as canonical JSON). The format is JSON (`lock_version = 1`), sorted, so that it diffs cleanly. `update` compares the working tree against it to detect drift. CI compares the PR against the **base branch's** `.countersign.lock` and `.countersign.toml` ([0004](0004-enforcement-layers.md) R11), so a PR cannot silently hand-edit a managed file and rewrite `.countersign.lock` to match.

### `countersign adopt` (in a repository)

1. Takes the policy from an existing `.countersign.toml`, or builds it from options: `--name` (default: the directory name), `--maintainer` (default: the human identity's login), `--accepted-bot` (default: the bot of the agent identity whose scope matches this repository), `--modules` and `--engine` (default `vendored`). The TUI (#23) will ask instead. Content always comes from the installed tool's templates, so running `adopt` (agents included) can only install reviewed countersign content. Blocks are appended to existing files without markers, and hook entries are merged into existing settings; neither counts as a conflict. Broken markers or unparseable JSON must be fixed by hand, whatever the flags. `--dry-run` prints the plan.
2. If files already exist and differ from what countersign would write, they are listed as conflicts, and nothing is written until each one is resolved:
   - `--adopt-existing`: keep the file as it is and record it as ejected;
   - `--overwrite`;
   - or edit the file first.
3. Writes the files, `.countersign.toml` and `.countersign.lock`. Activates the hooks (`core.hooksPath`) and prints the next steps: `countersign protect` (human) and `countersign doctor`.

### `countersign update` (in a repository)

1. Requires a clean working tree. Creates the branch `countersign/update-<version>` from the up-to-date default branch.
2. The target is **the installed tool's version**. To move to another version, install that tool version; this keeps template content and code in sync.
3. Runs the migrations between the old and new versions in order (`src/countersign/migrations/`: renames, removals, config schema bumps).
4. For each managed file, block or entry:
   - unchanged since the lock: replace it;
   - modified: report it, and do not replace it (unless `--force`).
   - A file no longer shipped is deleted if unmodified.
5. Writes the new lock and version. Commits with `git agent commit` when an agent runs it, or a normal signed commit when a human does. Then prints `git agent-push` and the PR command, or with `--open-pr` does both.

This is the "pull the skeleton's changes into my app" flow: `uv tool install …@vX`, then `countersign update --open-pr`, review, squash-merge.

**As built (#17):**
- `update` writes the changes into the working tree and stops. It prints the commit command for agents (`git agent commit`) and for humans (a signed `git commit -s`), because the tool can't reliably tell which one is running.
- **Branch and pull request (#54, `countersign.publish`):** `--branch` creates `countersign/update-<version>` from the up-to-date default branch. `--open-pr` also commits, pushes and opens the PR.
  - The caller says who is acting; the tool never guesses. `--open-pr` acts as the agent. `--open-pr --as-human` uses the human's signature and `gh` login, and is human-only. Detecting a terminal was rejected, because an agent can have one.
  - It stops before committing when modified files were kept. After `--force` over a modified protected file, the commit lock (0004, R11) refuses the agent's commit, so a human finishes.
  - When nothing changes, the branch is removed again.
- The migrations framework comes with the first migration. None is needed yet.
- "Modified" means the content countersign owns differs from its lock hash. A modified file **keeps its old lock row**, so it stays flagged by `status` until it is resolved with `--force`, `eject`, or by moving the change upstream.
- Content no longer shipped is removed only when unmodified. For a block, only the block is removed and the rest of the file stays. Hook entries of a dropped harness module are left for the human.
- Exit codes: 3 when modified content was kept, 1 for errors.

### `countersign status`

Prints the installed tool version, the repository's pinned version, drift (modified managed files and blocks), pending changes (what `update` would write), and hook activation. It exits 3 when there is drift. `doctor` will include it.

### `countersign eject <path>`

Records a managed path in `ejected` (`.countersign.toml`) and drops **only that path's** lock row. Every other row keeps its hash, so an eject never blesses an unrelated local modification. `update` then leaves the path alone. It is **human-only** (presence proof; the guard blocks agents), because it changes the protected policy file.

### Migrating the current repositories

- **countersign itself:** it develops the templates in `src/countersign/templates/` and also adopts itself, so its own `AGENTS.md`, `CODEOWNERS`, hooks and CI come from the same managed content. During development before a new release tag exists, `countersign update --from-source` (valid only inside the `countersign` repository) renders managed files directly from the working tree's `src/countersign/templates/` and `./scripts/check.sh` asserts zero drift between `src/countersign/templates/` and the repository's own adopted files. That makes every template PR its own first adoption test. `update --from-source` is **human-only**: it renders agent-editable source into the live adapters, so an agent runs everything up to it, and the human runs it before merging when a PR changes adapter templates (0004, "R11: which guard is live").
- **ledge-rs:** `countersign adopt --adopt-existing`. Then reconcile the PR 186 files against the managed versions, move the clean-room adapters into `extra_engines`, keep the clean-room sections in the project part of `AGENTS.md`, and open the rework of PR 186 as "adopt countersign vX".
- `git scaffold` and the zsh `git init` wrapper are retired. The dotfiles wrapper may call `countersign adopt` in `~/code/mine/*`, but that stays personal and outside countersign.

### Failure modes

| Failure | Behavior |
| --- | --- |
| Tool older than the repository's pinned version | `update` refuses ("install countersign ≥ X"); `doctor` warns |
| Interrupted `update` | All writes happen in the working tree on a dedicated branch; `git checkout -- . && git clean` (or deleting the branch) restores the previous state |
| Block markers deleted or duplicated by hand | `update` stops with the line numbers; it never guesses |
| JSON settings file not parseable | Stop; never overwrite user content |

## Alternatives considered

- **Merge the skeleton's git history** (`git pull` from the countersign remote, or `git subtree`). Rejected: squash-only merges (ADR 0002) drop the merge parent, so every following pull conflicts again. It also mixes countersign's history into every project.
- **Copier- or Cruft-style 3-way template updates.** Rejected for v0.1: they need the old template version at update time plus a merge engine, and they normalize local edits to shared rules instead of pushing them upstream or into config. They can be revisited if `eject` turns out to be too coarse.
- **Git submodule with the managed files.** Rejected: hooks, harness and CI paths are fixed at the repository root, submodules are easy to leave uninitialized, and the version pin would be invisible in review.
- **Install everything through the tool (nothing vendored).** Rejected: CI and harness adapters would need the tool at exactly the pinned version. Vendored, stdlib-only managed files run with plain `python3`.

## References / Sources

| Source | Accessed | What it informed |
| --- | --- | --- |
| [uv: Using tools](https://docs.astral.sh/uv/guides/tools/) | 2026-12-21 | `uv tool install` from git sources (`@ref` pins a tag or commit); re-install to change the pinned version |
| [Textual](https://textual.textualize.io/) | 2026-12-21 | TUI framework (MIT); suspending the app to hand the terminal to `ssh-keygen` (0005) |
| Gian's decisions (issue #2) | 2026-12-21 | Squash-only `main`; updates arrive as PRs; `uv tool` installable |
