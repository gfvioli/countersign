# 0004: Enforcement layers and rule catalog

- **Status:** Draft
- **Date:** 2026-12-21
- **Modules:** `tools/countersign/guard.py` (vendored), `tools/countersign/policy.py` (vendored CI check), `.githooks/`, `.github/workflows/countersign.yml`, `countersign.protect`

## Problem & Scope

`AGENTS.md` states the rules. This note decides **where each rule is enforced**, so that the rules bind every contributor and every agent, including agents in harnesses countersign has no adapter for, and agents that ignore instructions ([0001](0001-overview-and-trust-model.md) I5).

Today:
- the guard and the git hooks only run where they are installed;
- nothing checks PR provenance on GitHub;
- the rulesets are incomplete. ledge-rs requires no status checks; countersign has no pull-request rule; both allow merge commits.

## Design & Invariants

### The four layers

| Layer | Runs | Binds | Role |
| --- | --- | --- | --- |
| **L1 Guard** | Before every agent tool call (Claude Code, pi, Antigravity adapters) | Agents in supported harnesses | Fast, fail-closed feedback ("use `git agent rebase`"). Not a sandbox |
| **L2 Git hooks** | `commit-msg`, `pre-push`, wherever `core.hooksPath` is set | Anyone who ran `adopt` or `doctor --fix` | Catch DCO, Conventional Commit and signature mistakes before CI minutes |
| **L3 CI policy check** (`countersign / policy`) | Every PR, on GitHub | **Everyone** (a required status check) | Provenance and process rules that can be read from the PR |
| **L4 GitHub settings and rulesets** | Every ref update, on GitHub | **Everyone, including the App** | Who can change the default branch, and how |

A rule is **covered** when L3 or L4 enforces it. Rules that can only run in L1 or L2 are recorded as trust assumptions (see the last section).

### Rule catalog

| # | Rule | L1 | L2 | L3 | L4 |
| --- | --- | --- | --- | --- | --- |
| R1 | Every PR commit is `Verified` and attributable (classification below) | – | pre-push | **yes** (classification; also covers fork PRs) | **`required_signatures` on all branches** (pushes to this repository) |
| R2 | Agents never commit, rebase, cherry-pick, revert, merge, `am` or `pull` raw (they always go through `git agent`) | yes | – | via R1 | – |
| R3 | Every commit signed off (DCO) | – | commit-msg | **yes** | – |
| R4 | PR title is a Conventional Commit (it becomes the squash subject) | – | – | **yes** | – |
| R5 | Changes reach the default branch only through a PR | yes (push to main) | pre-push | – | **`pull_request` rule, no bypass** |
| R6 | At least 1 approval; stale approvals dismissed; the latest push approved by someone other than its pusher; **code-owner approval on all paths** (`*`), with CODEOWNERS listing only the human `maintainers` | – | – | – | **`pull_request` rule + CODEOWNERS** |
| R7 | Only humans merge (agents never do) | yes (`gh pr merge`, merge APIs) | – | – | **"restrict updates" ruleset; bypass = maintainers, never the App** |
| R8 | Squash-only merges | – | – | – | **`pull_request` rule allowed method: squash; repo settings: squash only** |
| R9 | No force pushes or deletions of the default branch | – | – | – | **`non_fast_forward`, `deletion`** |
| R10 | Required checks pass on the up-to-date branch | – | – | – | **`required_status_checks` (strict)** |
| R11 | Managed files are not modified (lock matches base branch, except explicit `update`/`eject`/config renders) | **yes** (blocks agent writes to `.agents/`, `.claude/`, `.pi/`, `.githooks/`, the **live** guard, `.countersign.toml`, and `[guard] extra_engines`, never overridable; `[guard] locked_paths` under the separate, overridable rule `no-locked-path-change`; see "R11: which guard is live") | – | **yes** (evaluated from base branch) | – |
| R12 | ADRs are never marked `Accepted` by hand | yes | – | **yes** (diff check, ignoring `adr-accept` commits) | – |
| R13 | No releases or publishing by agents; release secrets isolated from branch workflows | yes | – | – | **tag ruleset: creating `v*` tags restricted to maintainers and the release App, which tags only after a human merges its release PR ([releasing](../guides/releasing.md)); publishing secrets stored in tag/reviewer-gated GitHub Environments, never repo-wide Actions secrets** |
| R14 | Agents never cancel or re-run CI | yes | – | – | App has `actions: read` only |
| R15 | Agents never read credentials (SSH keys, App keys, token cache, `gh` login, git credentials) | **yes** | – | – | – (local only) |
| R16 | Agents never use the human's `gh` login | **yes** (below) | – | – | – |
| R17 | Agents never change repository settings or rulesets | yes (`countersign protect` is human-only) | – | – | App has no `administration` permission |
| R18 | Agents never bypass hooks (`--no-verify`, unsetting `core.hooksPath`) | yes | – | via R3/R11 | – |
| R19 | **Agents never approve PRs** (they open them; humans approve) | yes (`gh pr review --approve`; review APIs with `event: APPROVE`) | – | – | **R6 on PRs opened by agents: a human code owner must approve.** On a PR opened by a code owner, GitHub counts a bot's approval, so there the guard (L1) is the only protection; a maintainer still has to merge |

### R1: commit classification in the CI policy check

`policy.py` first checks `pull_request.commits <= 250` on the PR metadata object (`GITHUB_EVENT_PATH` or `GET /repos/{o}/{r}/pulls/{n}`), failing explicitly if exceeded because `GET /repos/{o}/{r}/pulls/{n}/commits` silently truncates at 250 items. It then paginates `GET /repos/{o}/{r}/pulls/{n}/commits?per_page=100` (1–3 calls) and classifies each commit against `[agents] accepted_bots` loaded from the **PR base branch's** `.countersign.toml` (never the PR head, so a PR from an unknown bot cannot authorize itself in the same PR):

| Author | Committer | `verified` | Classification | Result |
| --- | --- | --- | --- | --- |
| Bot in `[agents] accepted_bots` | `GitHub` (web-flow) | true | **agent commit** | pass |
| `github-actions[bot]` | `GitHub` (web-flow) | true | **ADR acceptance commit** (iff every changed path in the commit matches `docs/adr/**`) | pass (fails if any path outside `docs/adr/**` is touched) |
| A human GitHub user | The same user | true | **human commit** | pass |
| A human GitHub user | `GitHub` (web-flow) | true | **human web or API edit** | pass |
| Bot in `accepted_bots` | A human GitHub user | true | **human-rewritten agent commit** (e.g. the human rebased an agent PR) | pass, listed in the summary |
| A human user | A bot | any | agent rewrote a human's commit | **fail** ("ask the author to re-sign") |
| Any bot not in `accepted_bots` (other than `github-actions[bot]` on `docs/adr/**`) | any | any | unknown agent | **fail** ("add it to `.countersign.toml` in a separate PR") |
| any | any | false | unverified | **fail** |

Two rows the table leaves implicit are decided as follows. A human commit rewritten by another human (a maintainer rebasing a contributor's PR) passes and is noted. A commit whose author email isn't linked to any GitHub account fails as **unattributable**. Bots are recognized by `type: Bot` or the `[bot]` suffix. The changed files (for the ADR-acceptance row) and the ADR diffs (R12) come from the local checkout (`git diff-tree`, `git show`), not from per-commit API calls, so a 250-commit PR costs at most three API calls. `policy.py` reads the base branch's `.countersign.toml` from the base commit. Without one, no bot is accepted.

The check writes a job summary: one row per commit (sha, class, author, committer, verification reason). This is the per-PR provenance record, and it stays retrievable after the squash through `refs/pull/<n>/head`.

**External contributors:** their bots must be listed in `accepted_bots` before their agent commits pass. Adding a bot is itself a PR reviewed by a code owner, so a maintainer explicitly vouches for each new agent. Squash-merged PRs keep the full provenance record on the PR. The squash commit itself is created and signed by GitHub at the moment a human merges.

### R7: "only humans merge", enforced by GitHub

Rulesets combine, and the most restrictive rule wins. countersign owns three:

- **`countersign: all branches`** (`~ALL`): `required_signatures`. **No bypass actors.** Pushes to this repository can only add verified commits, so R1 holds on GitHub for same-repository PRs. Fork PRs are covered by L3. This works with `git agent-push`, because it only ever creates commits through the API, which GitHub signs.

Two of them are on the default branch:

- **`countersign: default branch`**: `pull_request` (with R6 and R8), `required_signatures`, `required_status_checks` (strict; `countersign / policy` plus `[protect] required_checks`), `non_fast_forward`, `deletion`. **No bypass actors** ([ADR 0002](../adr/0002-squash-merges-and-human-merge-authority.md), amendment of 2027-01-01): a maintainer uses the bypass of `countersign: merge authority` for every merge, and it must not skip the review as well.
- **`countersign: merge authority`**: `update` ("restrict updates": only actors with bypass permission can update the ref). **Bypass:** the same human-maintainer role/team actors (`RepositoryRole: Admin` on personal repos; `Admin`/`Maintain` or an explicit maintainers `Team` on organization repos—GitHub repository rulesets do not accept individual user logins). Never `Integration` (App) actors.

The App has `contents: write`, so it could call the merge API. Under "restrict updates" the merge is rejected because the App is not a bypass actor. Human maintainers merge through the UI or API: on normal agent-opened PRs their approval satisfies R6, they merge with the `merge authority` bypass (`--admin` in `gh`), and `pull_request` bypass mode never allows direct pushes to `main`.

**Verified on GitHub (`#20`, 2027-01-01, on a throwaway public repository):**

| Question | Result |
| --- | --- |
| Does "restrict updates" stop an App from merging? | **Yes.** GitHub refuses the merge API and `gh pr merge --admin` ("Cannot update this protected ref"), even on an approved PR |
| Can a maintainer merge with `bypass_mode: "pull_request"`? | **Yes**; `"always"` is not needed. With `gh`, every merge needs `--admin`, even after approval, because using the bypass is explicit |
| Can a maintainer with that bypass skip the review? | **Not when `countersign: default branch` has no bypass actors** ("Waiting on code owner review"). If it had them, the `--admin` that every merge needs would skip the review too |
| Does an App's approval count? | **Yes** towards the number of approvals. On an agent's PR the code owner's review is still required. On a PR **opened by the only code owner**, the App's approval was enough and the PR merged |
| Can an agent open a PR upstream from a fork, when its App is not installed there? | **No**: HTTP 403. The contributor opens it with the command `git agent-push` prints |
| Does the `adr-accept` status commit dismiss the approval? | **Yes** (PR `#3`): the maintainer approves a second time |

`reviewDecision` and `mergeStateStatus` do not show whether the code-owner rule is met: an approved and mergeable PR is `APPROVED` and `BLOCKED` at the same time. Only a merge attempt shows it.

### R16: the human's `gh` login

`gh` stores the human's token locally, so an agent shell can run `gh pr merge` or `gh api -X PUT …` **as the human**, unless the command is made to use the agent's token. The guard:
1. Blocks every `gh` invocation that does not run under `countersign exec -- gh …`, or with `GH_TOKEN`/`GITHUB_TOKEN` set inline from `countersign token`. (Waves 1–2 temporarily accepted the pre-countersign `gh-app-token` helper's inline form; #41 retired it once `identity import` had migrated the maintainer's machine. Any mention of the helper is now blocked.)
2. Always blocks `gh auth token`, `gh auth status --show-token`, `gh auth login|logout|refresh|setup-git`, `gh secret`, `gh variable` and `gh ssh-key`.
3. Protects `~/.config/gh/` under R15, and protects `.agents/`, `.claude/`, `.pi/`, `.githooks/`, the live guard, and `[guard] extra_engines` against agent writes under R11 so an agent cannot overwrite the live guard mid-session to bypass R15/R16.

The human uses their own `gh` freely in their own terminal; the guard only sees agent tool calls.

### R11: which guard is live

L1 self-protection guards the code that is **actually enforcing** in the current session. Protecting a fixed path would block development of countersign itself, whose job is to change the guard. The engine therefore protects the directory it is running from when that directory is inside the repository, and otherwise leaves the in-repository copy editable:

| Repository | Harness adapters call | Live guard | `tools/countersign/` and `src/countersign/` |
| --- | --- | --- | --- |
| Adopting repositories (default, `[guard] engine = "vendored"`) | `python3 tools/countersign/guard.py <mode>` | the vendored copy, pinned by `.countersign.lock` | **write-protected** (the live guard) |
| countersign itself (`[guard] engine = "installed"`) | `countersign guard <mode>` (the `uv tool` install) | the installed package under `~/.local/share/uv/tools/countersign/` | ordinary source, editable; the vendored copy is checked byte-identical to `src/countersign/guard.py` |

- In both cases the adapters (`.agents/`, `.claude/`, `.pi/`, `.githooks/`), the policy file `.countersign.toml`, `[guard] extra_engines`, countersign's user config and state, and the installation itself (`~/.local/share/uv/tools/countersign`, `~/.local/bin/{countersign,git-agent,git-agent-commit,git-agent-push}`) are write-protected. Installing, upgrading or removing countersign with `uv tool`/`pipx` is blocked too: it would swap the live guard.
- `[guard] locked_paths` are write-protected by their own rule, `no-locked-path-change`, which a signed `countersign override` can relax ([0005](0005-human-presence-and-overrides.md)). A locked path that is, is inside, or contains one of the guard paths above stays under `no-guard-tampering`, so an override never reaches the guard.
- **Commit/push lock (#31).** Tool-call checks miss writes made by a script, so the commits are checked too (`countersign.pathlock`):
  - `git agent-push` refuses the agent's unpublished commits when their result changes a protected path. `git agent commit` runs the same check earlier, on what git reports it would commit. The other `git agent` subcommands replay existing commits and are checked at push.
  - The protected paths come from the default branch's `.countersign.toml`, whatever `--base` says, so a branch cannot unlock itself.
  - The only change accepted without an override is the exact output of `countersign update` (installed tool, without `--force`), found by replaying the update on a scratch copy of the default branch. In `.countersign.toml` that is the version line. After `update --force` over a modified protected file, or `update --from-source`, a human commits the protected files.
  - A default branch without `.countersign.toml` locks nothing, so an agent can commit the result of `countersign adopt`.
- An agent can change an adapter's *source* (`src/countersign/templates/…` from wave 3), but the rendered adapters only change when a human runs `countersign update --from-source` (human-only). The installed guard only changes when a human reinstalls it. So an agent can never edit the guard that is checking it, in either kind of repository.
- After the built-in rules allow a call, the guard dispatches it to every `[guard] extra_engines` entry (`check-tool` protocol: `{"tool", "input", "cwd"}` JSON on stdin; exit 0 allows, anything else blocks with stderr as the reason; a missing, crashing or hanging engine blocks, with a 10 s timeout).
- With `engine = "installed"`, a missing `countersign` command blocks every tool call with an install hint (fail closed). Adapters add `~/.local/bin` to `PATH`, because GUI harnesses often start without it.
- Claude Code blocks a call only on exit code `2`; any other non-zero exit lets it through. The engine therefore exits `2` on errors too, and the Claude adapter maps any other failure (for example a missing interpreter) to `2`.
- `.countersign.toml` `[guard] engine` is read only when `adopt`/`update` render the adapters; the guard never reads it at runtime, so an agent editing it on a branch changes nothing until a human renders and merges the result.

### `countersign protect` (human-only, [0005](0005-human-presence-and-overrides.md))

1. **Plan:** read `.countersign.toml` and the current settings, Actions workflow permissions, CODEOWNERS status, and rulesets (`GET /repos/{o}/{r}`, `GET /repos/{o}/{r}/actions/permissions/workflow`, `GET /repos/{o}/{r}/codeowners/errors`, `GET /repos/{o}/{r}/rulesets`), and print a diff of the target state.
   - Repository merge settings: `allow_squash_merge: true`; `allow_merge_commit: false`; `allow_rebase_merge: false`; `squash_merge_commit_title: PR_TITLE`; `squash_merge_commit_message: PR_BODY`; `delete_branch_on_merge: true`.
   - Actions workflow permissions (`PUT /repos/{o}/{r}/actions/permissions/workflow`): `default_workflow_permissions: "read"` and `can_approve_pull_request_reviews: false`, so branch workflow modifications made with `workflows: write` ([0002](0002-identities-and-credentials.md)) never inherit write tokens or PR-approval rights.
   - The three branch rulesets above, plus the tag ruleset (R13).
   - Verification that `.github/CODEOWNERS` (managed in git by `adopt`/`update`, [0003](0003-distribution-and-updates.md)) is already committed on the default branch, lists only `[project] maintainers` for `*`, and reports zero syntax/permission errors from `/codeowners/errors`.
2. **Apply** only after a presence proof, with the human's own `gh` login. Rulesets are matched by name: created if missing, updated in place if they drift. Rulesets that countersign does not own are left untouched and reported. If GitHub returns HTTP `403` because the repository is private on GitHub Free (where rulesets and enforced CODEOWNERS are unavailable), `protect` and `doctor` report that `L1–L3` are active while `L4` requires a public repository or GitHub Pro/Team.
3. `--plan` alone is not human-only and needs no proof. `doctor` runs it and reports drift.

### Who can approve: author, last pusher and bypass

GitHub never counts a PR author's approval of their own PR, and R6 requires the most recent push to be approved by someone other than its pusher. For a single maintainer:

| PR opened by | Latest push by | Maintainer's approval sufficient? |
| --- | --- | --- |
| Agent (bot) | Agent (bot) | **Yes**: the normal case, no bypass needed |
| Agent (bot) | Maintainer | No: the agent pushes again (an empty commit is enough), or another human approves |
| Maintainer | anyone | No: the author can't approve, so another human must. A single maintainer lets the agent open the PR instead |

### ADR acceptance under the rulesets

countersign keeps the ledge-rs mechanism, which Gian chose (2026-12-21) because it works well there. When an ADR approver approves, `adr-accept.yml` makes a GitHub-signed commit on the PR branch that turns `Proposed` into `Accepted (date, approver; #PR)`. Then the PR is merged. The managed workflow is synced from ledge-rs's newer copy in wave 1.

How it interacts with R1 and R6:

- **Base-branch approvers, no personal defaults:** `adr-accept.yml` reads `[project] maintainers` (or `vars.ADR_APPROVERS` when explicitly configured, with no hardcoded username fallback; until `.countersign.toml` exists in wave 3, `vars.ADR_APPROVERS` is required and the job fails with a clear message when it is unset) and `tools/countersign/accept.py` from the PR **base branch** (`github.event.pull_request.base.sha`) before checking out the PR head's `docs/adr/` files, so a PR cannot escalate who counts as an ADR approver or execute untrusted script changes under `contents: write`.
- **Two-click approval flow (confirmed on PR `#3`):** the `github-actions[bot]` status commit is a new push after the first approval (classified under R1's narrow ADR-acceptance row). With "dismiss stale approvals" and "most recent push approved", **ADR PRs require a second approval click** after the status commit. Because the pusher is `github-actions`, the maintainer can approve it without needing any bypass. Non-ADR PRs are unaffected.
- **No `after-merge` direct-push job:** a post-merge direct commit to `main` cannot run under "PR required" without bypassing `main`, and **`github-actions` is never added as a bypass actor** (any workflow with `contents: write` could otherwise push to `main`). The `after-merge` job is therefore retired from the managed `adr-accept.yml` template. Same-repo ADR PRs always run `on-approval` before merge; external fork ADR PRs (where `GITHUB_TOKEN` cannot push to the fork branch) are accepted either by pulling the fork branch into a maintainer branch before merge or via a small follow-up PR.

### The CI policy workflow

- `.github/workflows/countersign.yml` (managed) runs on `pull_request` with `permissions: contents: read, pull-requests: read`.
- **Tamper-resistant evaluation from base:** the workflow checks out `github.event.pull_request.base.sha` to obtain the trusted `tools/countersign/policy.py`, `.countersign.toml` (`accepted_bots`, `maintainers`, `ejected`), and baseline `.countersign.lock`, and fetches `github.event.pull_request.head.sha` to inspect the PR's commits and tree diff. A PR therefore cannot spoof a green check by editing `policy.py` or rewriting `.countersign.lock` hashes in place. Under R11, managed files and `.countersign.lock` may differ from the base branch only when `.countersign.toml` updates `countersign = "<version>"`, `modules`, `ejected`, or rendered template variables (or inside `countersign` itself when `src/countersign/templates/` is updated in sync), and the job summary calls out any managed-file update explicitly for the human reviewer.
- **As built (#19):**
  - Module `ci`. Two jobs: `countersign / policy` (the required check) and `countersign / guard`, which runs the PR's vendored guard on known good and bad calls. The policy job never runs PR code.
  - The job reads `policy.py` and `accepted_bots` from the base commit. Drift is measured from the merge base, so an update merged into the base later is not blamed on the PR.
  - Managed content that changes must match the PR's lock, and is allowed only when `.countersign.toml` changes the version, `modules`, `ejected`, `[project]` or `[guard] engine`. In countersign's own repository (engine `installed` and the template source present on the base) a matching lock is enough, because its tests compare the root with the templates.
  - The summary lists updated managed files and changes to adapters, `.countersign.toml`, `extra_engines` and `locked_paths`. These are notes, not failures: CI cannot see a local override, and a code owner reviews the PR.
  - When the base has no `policy.py` yet, the job passes with a notice. A PR cannot cause this, because the script is read from the base.
  - **Limit:** for `pull_request`, GitHub runs the workflow file from the PR, so a PR can weaken `countersign.yml` itself. The required code-owner review covers this.
- Fork PRs work, because all inputs are readable with the read-only token. The check never needs secrets, and nothing runs on `pull_request_target`, so fork code never runs with write access.

### Harness coverage

| Harness | L1 adapter | Notes |
| --- | --- | --- |
| Claude Code | `.claude/settings.json` hooks | PreToolUse; exit code 2 blocks the call |
| pi | `.pi/extensions/countersign.ts` | Blocks `tool_call`; fails closed when the engine is missing |
| Antigravity | `.agents/hooks.json` | JSON decision on stdout |
| Codex, Cursor, Copilot agent, Aider, others | none | **L2–L4 only.** `doctor` says so. Adapters are added when those harnesses document hook APIs |

### Trust assumptions (enforced locally only, or not at all)

- A human **who knowingly gives an agent their key passphrase or `gh` login** defeats attribution, and nothing on GitHub can detect it.
- An agent that evades the guard can approve a PR **opened by a code owner**, and GitHub counts it. A maintainer still has to merge it.
- The guard is a guardrail, not a sandbox. Deliberately obfuscated commands (a Python subprocess, `'git' commit`) can get past L1. They still hit L3/L4 on GitHub: an unverified or misattributed commit fails R1, and merges are blocked by R7.
- Future hardening, not in v0.1: run agents as a **separate OS user** that has no access to the human's home directory. That would make R15 and R16 hold even against deliberate evasion.

## Alternatives considered

- **Local enforcement only (current state).** Rejected: it binds nobody who doesn't install it.
- **A GitHub App webhook service that checks PRs.** Rejected for v0.1: it needs hosting, which costs money and is out of policy. A CI workflow plus rulesets gets the same coverage at no hosting cost.
- **Relying on the all-branches signature ruleset alone, without the L3 classification.** Rejected: signatures prove *verified*, not *who*. A commit from an agent identity that isn't accepted, or an agent rewriting a human's commit, is still signed. Fork PRs are not covered by the upstream ruleset either.

## References / Sources

| Source | Accessed | What it informed |
| --- | --- | --- |
| [Available rules for rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) | 2026-12-21 | Restrict updates (only bypass actors); the `pull_request` rule options (dismiss stale, most recent push, code owners, allowed merge method) |
| [About rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets) | 2026-12-21 | Layering: the most restrictive rule wins (the two-ruleset design for R7) |
| [About commit signature verification](https://docs.github.com/en/authentication/managing-commit-signature-verification/about-commit-signature-verification) | 2026-12-21 | Web-flow signatures and bot signatures (R1 classification) |
| Black-box: `gfvioli/countersign` rulesets and settings, `guarapiche-labs/ledge-rs` ruleset | 2026-12-21 | Current gaps: no PR rule on countersign, empty required checks on ledge-rs, merge commits allowed (PR 1 landed as a merge commit) |
