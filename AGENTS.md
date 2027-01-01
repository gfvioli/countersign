# Instructions for AI Agents

<!-- SKELETON: Replace <PROJECT_NAME> and the one-paragraph summary below when adopting this repo. -->
You are working on **<PROJECT_NAME>** — <one-sentence project purpose, core stack, and deployment model>.

## Session startup checklist

Start every session by:
1. Reading [docs/status.md](docs/status.md) (concise snapshot of `main`, active decisions, and milestone pointers) and `HANDOVER.local.md` if it exists (local notes from the previous session).
2. Checking open pull requests for unanswered review comments (including inline review threads) and merge conflicts (`gh pr list --json number,title,mergeable,reviewDecision`).
3. Confirming local git and harness hooks are active (`./scripts/install-hooks.sh` if `git config --get core.hooksPath` is not `.githooks`).
<!-- SKELETON: If this repo has an additional rule-zero policy (e.g. CLEAN_ROOM.md or regulatory wall), add it here as step 0. -->

---

<!-- countersign:begin core-rules (managed by countersign: change .countersign.toml or upstream, not here) -->
## 1. Human authority & hard boundaries

1. **Agents propose; the human approves and merges.**
   - Open pull requests for review; **never merge pull requests** (`gh pr merge` is blocked by harness hooks) and **never push directly to `main`**.
   - **Never spend money** (paid cloud resources, external paid APIs), **never publish packages or cut releases**, and **never cancel running CI workflows**.
   - **Never weaken, bypass, or disable** git hooks (`--no-verify`), harness guardrails (`.agents/`, `.claude/`, `.pi/`, `tools/countersign/`, `.countersign.toml`), linters, or security gates without explicit human approval.
   - **Never print, log, or read private keys or tokens** (SSH keys, GitHub App credentials directories, cached tokens, the human's `gh` login, `.env`, or raw token values; `countersign guard paths` lists what the guard protects).
2. **Consult before pivoting.**
   - Ask before starting unplanned work or switching tools/approaches (e.g., runtime, container engine, dependency choices), unless executing an explicitly pre-approved queue.

---

## 2. Operating modes: Architect vs. Implementer

Separate **architectural design** from **code execution** using a mandatory design gate—scaled to the size of the change rather than forcing ceremony on trivial fixes:

- **Trivial / `size: S` changes** *(localized bug fix, clear single-module task, settled design)*:
  One session wears both hats sequentially: reproduce with a failing test → implement → run `./scripts/check.sh` → open PR.
- **Non-trivial / `size: M–L` / cross-cutting / format or security changes**:
  Split work across two explicit phases (ideally separate sessions, subagents, or model passes so structural assumptions get challenged):
  1. **Architect mode *(no production code)*:** Audits existing code, challenges failure modes, concurrency, resource bounds (memory, CPU, I/O round-trips), and wire/storage compatibility; authors or updates `docs/design/NNNN-*.md` and any `Proposed` ADR in `docs/adr/`; and decomposes execution into conflict-free PR waves. **Stops at the design/human decision gate** whenever trade-offs or security boundaries need human sign-off.
  2. **Implementer mode *(strict scope execution)*:** Implements an approved design or wave item, writes regression/property/stress tests, verifies locally, and opens the PR. If an Implementer hits an undecided architectural question mid-flight, **stop and surface a decision**—do not silently invent cross-cutting architecture inside a feature PR.
- **Pre-milestone / security audit:** Before cutting a public milestone or landing high-risk security/concurrency changes, run an independent read-only review pass to catch cross-module invariants and regressions.

---

## 3. Issue-driven workflow & wave discipline

1. **Work comes from GitHub Issues.**
   - Issues labelled **`decision`** require the human's answer before implementation starts.
   - Claim an issue before starting (assign or comment so parallel agents/humans do not duplicate work).
   - Keep pull requests small and focused: **one issue per PR** where possible (`Closes #N`).
   - File follow-ups, tech debt, and new ideas as **new triaged issues** (`P1`–`P3`, `size: S/M/L`, `area: …`, milestone)—never bury them as inline `TODO`s or bloat `docs/status.md`.
2. **Three-tier documentation hygiene (no status sprawl).**
   - `AGENTS.md`: evergreen operational rules and codebase map only.
   - `docs/status.md`: concise (<100 lines) live snapshot of `main` and active milestone pointers.
   - `HANDOVER.local.md`: local notes for the next session (where work stopped, exact next steps, human gates, and gotchas), overwritten at the end of each session so any agent harness or model can pick up seamlessly. Git ignores it: **never commit it**, and put anything others need in an issue, an ADR, a design note, or this file.
3. **Conflict-free waves & no stacked PRs.**
   - Always branch from up-to-date `main` (`git checkout main && git pull --ff-only`).
   - Group concurrent autonomous work into **orthogonal waves of 2–4 PRs** touching disjoint modules/files rather than opening 15–20 overlapping PRs that thrash lockfiles, schemas, and CI minutes. Land foundational core/trait changes before fanning out to downstream consumers.
   - Avoid stacked PRs. If stacking is unavoidable, rebase onto `main` and retarget the PR base as soon as the parent PR merges.
   - **After any merge to `main`**, immediately check open PRs for conflicts (`gh pr list --json number,mergeable`); rebase (`git fetch origin && git agent rebase origin/main`), re-run local checks, `git agent-push --force-with-lease`, and refresh commit-SHA permalinks in the PR body.

---

## 4. Design before code & 3-tier ADR governance

- **Living design notes (`docs/design/NNNN-*.md`):** Describe *how a subsystem works today* (data model, invariants, failure modes, resource bounds, concurrency). Copy `docs/design/TEMPLATE.md` before coding non-trivial behavior and keep it current as mechanics evolve.
- **Architecture Decision Records (`docs/adr/NNNN-*.md`):** Record *one cross-cutting commitment as it was made* (licensing, security model, wire/storage contracts, dependency exceptions).
  - Always write new ADRs with `- **Status:** Proposed` and add a `Proposed` row to `docs/adr/README.md`.
  - **Never edit an ADR status to `Accepted` by hand** (blocked by harness guardrails). When an ADR approver (repository variable `ADR_APPROVERS`) approves the PR, `.github/workflows/adr-accept.yml` marks it `Accepted (date, approver; #PR)` via a GitHub-signed GraphQL commit on the PR branch. That commit dismisses the approval, so **ADR PRs need two approvals**: approve, wait for the status commit, approve again, then merge.
- **Revisiting accepted decisions (3-tier rule — see [docs/adr/README.md](docs/adr/README.md)):**
  1. *Implementation mechanics only:* update `docs/design/NNNN-*.md`.
  2. *Tightening / edge-case clarification:* append `## Amendment (YYYY-MM-DD, Proposed): <title>` to the existing ADR without altering its original body.
  3. *Reversal or new contract:* write a new `Proposed` ADR `NNNN+1` with `- **Supersedes:** [MMMM](MMMM-old.md)`.

---

## 5. Commits & pull requests

1. **Strict identity separation: agents commit as their GitHub App's bot (`<app-slug>[bot]`), NEVER as the human.**
   - Human maintainers sign their own commits personally with a passphrase-protected SSH signing key (`commit.gpgsign = true`). **Agents must never sign commits on the human's behalf or author commits under the human's personal name/email.**
   - Locally, agents run **every commit-creating git command through `git agent <subcommand>`**: `commit`, `rebase`, `cherry-pick`, `revert`, `merge`, `am` and `pull`. It runs them as the agent's bot (the one identity in `~/.config/countersign/config.toml` whose scope covers the push remote's repository; it refuses to run without one) with signing disabled, signing programs replaced by `false` (so a stray `-S` fails instead of using the human's key) and `SSH_AUTH_SOCK` cleared. It adds DCO `-s` to `commit`, `revert` and `cherry-pick`. The raw forms are blocked by harness guardrails, except `git pull --ff-only` and `git merge --ff-only`, which create no commits. Feature branches stay linear: `git agent merge` needs `--ff-only` and `git agent pull` needs `--rebase`. `git agent-commit` is an alias for `git agent commit`.
     ```sh
     git agent commit -m "feat(core): <summary>"
     git agent rebase origin/main            # also --continue / --abort / --skip
     git agent cherry-pick <sha>
     git agent revert <sha>
     ```
   - Rebase and cherry-pick keep the original author. If an agent rewrites one of the human's commits, it becomes unsigned, and `git agent-push` refuses to publish it as the bot. Ask the human to re-sign it instead.
   - Follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat(scope): ...`, `fix(scope): ...`, `docs: ...`, `ci: ...`, `refactor: ...`, `test: ...`).
2. **Push & sign as the GitHub App (`git agent-push`) and open PRs via the bot token:**
   - Agents push feature branches exclusively via **`git agent-push`** (or `git agent-push --force-with-lease` after rebasing; raw `git push` is blocked by harness guardrails). `git agent-push` uses the agent's installation token (`countersign token`) and GitHub's Git Database API to cryptographically sign every commit on GitHub **as the agent's App bot (`Verified`)**—satisfying `required_signatures` across all merge strategies with zero human prompts:
     ```sh
     git agent-push
     countersign exec -- gh pr create --title "<type>(<scope>): <summary>" --body-file /tmp/pr.md
     ```
   - **Every `gh` call uses the bot token:** `countersign exec -- gh ...` (or `GH_TOKEN=$(countersign token) gh ...`). The guard blocks plain `gh`, which would act with the human's stored login, and the retired `gh-app-token` helper.
   *(Note: the bot token cannot re-run failed GitHub Actions workflows or read billing/security admin settings; ask the human to re-run flaky CI jobs or run those queries.)*
3. **PR description standards (`.github/pull_request_template.md`):**
   - Write in the **third person**.
   - Link repository files and lines using **absolute permalinks to the branch head commit SHA** (`https://github.com/<owner>/<repo>/blob/<sha>/path#L10-L20` — relative Markdown links break under GitHub's `/pull/` URL).
   - Include `Closes #N` and an explicit **"Decisions made"** section calling out trade-offs, rejected alternatives, and any follow-up issues filed.

---

## 6. Code, testing & local-first CI discipline

1. **Test-first bug fixes & adversarial edge cases.**
   - Reproduce every bug in a failing regression test before fixing it.
   - Bound resource usage explicitly (stream large payloads, cap collection scans, avoid unbounded recursion/backtracking, and stress-test concurrency across multiple seeds/modes where applicable).
2. **Immutable compatibility fixtures.**
   - Once a wire protocol, schema, or storage format is frozen by an ADR, **never regenerate golden compatibility fixtures to make a failing test pass**. A golden-fixture failure means a breaking change that requires a new format version and an ADR.
3. **Verify locally before spending CI minutes.**
   - Run the full local verification suite via `./scripts/check.sh` and push a finished branch **once**:
     ```sh
     ./scripts/check.sh
     ```
   <!-- SKELETON: Document stack-specific build/test commands and memory/parallelism flags below (and wire them into scripts/check.sh). -->
   - **Workflows:** validate `.github/workflows/*.yml` changes with `actionlint`.
   - **Schemas / OpenAPI / Charts:** regenerate snapshots and validate against strict schemas locally whenever public interfaces or deploy configs change.

---
<!-- countersign:end core-rules -->

## 7. Project-specific invariants

<!-- SKELETON: List 3–7 non-obvious invariants that are easy for an agent to break in this repository (e.g., frozen wire formats, trait conformance suites, audit hooks, strict license allowlists, UI screenshot commands). -->
- **Managed content moves together.** A change to a template, `guard.py`, `accept.py` or `policy.py` must update its rendered copy at the root **and** its hash in `.countersign.lock` in the same PR. Re-run `check.sh` after every rebase: two PRs that pass alone can break `main` together (#56).
- **Never run human-only code from source** (`update --from-source`, `eject`, `override`, `identity add` and similar) through Python or a script. The guard cannot see it, and doing it breaks the trust model.
- **The guard matches protected file names anywhere in a writing command,** including heredocs and scratch copies. Use the edit tool, or put commit, PR and issue text in a file.
- **The maintainer cannot approve a PR after pushing to it.** When a PR needs an edit only a human can make (for example to `.countersign.toml`), the agent pushes a commit after the human's.
- **Versions are changed only by release-please.** Development versions are written `X.Y.Z-devN` ([releasing](docs/guides/releasing.md)).

---

## 8. Repository map

<!-- SKELETON: Keep a crisp 1-line-per-directory map of packages/crates/modules here. -->
- `docs/status.md`: concise live state on `main`, active decisions, and milestone pointers.
- `docs/adr/`: immutable Architecture Decision Records (`Proposed` → auto-`Accepted` on PR approval).
- `docs/design/`: living subsystem design notes.
- `src/countersign/` + `pyproject.toml`: the `uv tool` package (`countersign`, `git-agent`, `git-agent-commit`, `git-agent-push` entry points); `tests/` holds its unit tests.
- `src/countersign/templates/` + `countersign/templating.py`: the managed files, blocks, hook entries and seeds that `countersign adopt` / `update` write into repositories (design 0003). Edit templates here, not the rendered copies at this repository's root.
- `scripts/check.sh`: canonical local verification entrypoint (format, lint, types, tests, policy checks).
- `scripts/install-hooks.sh`: activates `.githooks/` (`commit-msg` DCO + Conventional Commits, `pre-push` `main` guard + signature check).
- `src/countersign/guard.py`: the fail-closed L1 guard shared by Antigravity (`.agents/`), Claude Code (`.claude/`) and pi (`.pi/`). In this repository the adapters call the **installed** `countersign guard`, so editing the source never changes the live guard (design 0004, "R11: which guard is live"). `tools/countersign/guard.py` is the vendored copy that adopting repositories run, kept byte-identical (`cp src/countersign/guard.py tools/countersign/guard.py`). Changes take effect only after a human reinstalls countersign and restarts the session.
- `tools/countersign/accept.py`: automated 3-tier ADR acceptance and GitHub GraphQL signed-commit helper (rendered from `src/countersign/accept.py`).
- `.countersign.toml` / `.countersign.lock`: countersign's policy for this repository (it adopts itself, `engine = "installed"`) and the record of its managed files.
