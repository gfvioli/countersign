# 0001: Overview and trust model

- **Status:** Draft
- **Date:** 2026-12-21
- **Modules:** all (this note maps them)

## Problem & Scope

countersign makes a simple promise about a repository: **every change is attributable either to a named human or to a named agent, and only humans decide what reaches the default branch.** Agents propose and humans countersign.

The current baseline (PR #1) keeps that promise only for one person, on one machine. Names, emails, App IDs and paths are hard-coded, and enforcement relies on a local guard that only works in the harnesses that load it. This note describes the generalized system: the actors, what each one is trusted with, where each rule is enforced, and how the parts fit together. Mechanics live in the topic notes:

| Note | Topic |
| --- | --- |
| [0002](0002-identities-and-credentials.md) | Human and agent identities, scopes, tokens, credential storage |
| [0003](0003-distribution-and-updates.md) | The `uv tool` package, managed repository files, `adopt` and `update` |
| [0004](0004-enforcement-layers.md) | Rule catalog: guard, git hooks, CI policy check, GitHub rulesets |
| [0005](0005-human-presence-and-overrides.md) | Human-only actions, proof of presence, signed overrides |
| [0006](0006-cli-and-tui.md) | Command tree, TUI wizard, dashboard |

Out of scope for v0.1: forges other than GitHub, GitHub Enterprise Server, Windows hosts, and secret storage in OS keyrings (credentials are files with strict permissions).

## Design & Invariants

### Actors

| Actor | Proves who it is with | May | May not |
| --- | --- | --- | --- |
| **Human contributor** | A GitHub account and a passphrase-protected SSH signing key | Sign their own commits; push their own branches; open PRs | Merge without the required approvals |
| **Maintainer** (a human with write or admin access) | Same as contributor | Approve and merge PRs; run human-only commands (`protect`, `override`, `identity grant`) | — |
| **Agent** (any AI harness acting on a contributor's behalf) | Its own GitHub App, one per owner account (installation tokens) | Commit as its bot; push feature branches; open PRs, issues and comments wherever its App is installed | Sign or author as a human; **approve PRs**; push to the default branch; merge; publish; change settings; read credentials |
| **GitHub** | Its web-flow signing key | Sign commits made through its API and web UI; enforce rulesets | — |

### Invariants

1. **Attribution.** Every commit that reaches a PR branch on GitHub is `Verified` (I1). It is either signed by a human's registered key, or created by an agent's GitHub App through the API and signed by GitHub for that App. A commit is never both, and never neither. See [ADR 0001](../adr/0001-agent-github-app-identities.md).
2. **Agents never hold human credentials** (I2). That covers the SSH signing key, the `gh` login and personal access tokens. Agent processes run with `SSH_AUTH_SOCK` cleared and signing programs disabled, and the guard blocks reads of credential paths.
3. **Agents propose; only humans approve and change the default branch** (I3). Agents open PRs as their bot. Merges are squash-only and require a human code owner's approval, and GitHub enforces this. A misbehaving agent cannot get around it. See [ADR 0002](../adr/0002-squash-merges-and-human-merge-authority.md).
4. **No personal defaults** (I4). No code path falls back to a specific person's name, email, App, path or approver. Missing configuration is an error that names the setup command to run.
5. **The authoritative checks run on GitHub** (I5). Rulesets and the CI policy check bind everyone, whatever their machine or harness. Local layers (guard, git hooks) give early, fail-closed feedback but are not relied on. See [ADR 0004](../adr/0004-layered-enforcement.md).
6. **Human-only actions need proof of presence that an agent cannot give** (I6). That proof is a fresh signature from the human's passphrase-protected key, typed at a real terminal. A `[y/N]` prompt is never enough. See [ADR 0005](../adr/0005-human-presence-proofs.md).

### Components

```
countersign (uv tool, Python package)              repository (managed files, pinned version)
├── countersign            CLI + TUI               ├── .countersign.toml   project config + pinned version
├── git-agent              commit as the bot       ├── .countersign.lock   managed-file hashes
├── git-agent-push         push, GitHub-signed     ├── tools/countersign/  guard engine, policy check (stdlib-only)
└── user config + credentials (per machine)        ├── .githooks/          commit-msg, pre-push
                                                   ├── .claude/ .pi/ .agents/   harness adapters → guard
                                                   ├── .github/CODEOWNERS  managed block: human maintainers
                                                   ├── .github/workflows/countersign.yml   CI policy check
                                                   └── AGENTS.md           managed block + project sections
GitHub: rulesets (applied by `countersign protect`), App installations, squash-only merges
```

The **tool** is installed once per machine and holds everything personal (identities, credentials). The **repository** holds everything shared (rules, the guard engine, hooks, CI policy) at a pinned version, so CI and every contributor run the same rules without installing anything extra. See [ADR 0003](../adr/0003-distribution-and-managed-files.md).

### Contribution flows

What decides the flow is **where the agent's App is installed**, not who the person is. Agents never approve or merge, in any flow.

- **App installed on the repository: the agent opens the PR itself.** This covers two cases:
  - The maintainer's own App on their own account: Gian's `gfvioli-personal-piagent` on `gfvioli/*`.
  - An App **owned by the organization**: `gfvioli-piagent` on `guarapiche-labs/ledge-rs`. An organization can own one App per member's agent, so teammates' agents work the same way, each under its own identity.

  The steps:
  1. The agent commits locally with `git agent commit`, as its bot, unsigned.
  2. `git agent-push` recreates the commits through the API, and GitHub signs them as the App.
  3. The agent opens the PR with its App token.
  4. A human code owner approves and squash-merges.
- **App owned by an outside account: work from a fork.** A private App can only be installed on the account that owns it. An outside contributor's App can therefore never be installed on the upstream repository.

  Example: **Alice contributes to countersign.** Her agent's App is `alice-agent`, owned by her account `alice`.
  1. Alice forks `gfvioli/countersign` to `alice/countersign` and installs `alice-agent` there.
  2. Her agent commits with `git agent commit` and runs `git agent-push` against her fork remote (passing `--base upstream/main` when `alice/countersign`'s `main` lags upstream; the identity resolver inspects Git's push remote so `gh repo fork` clones work without rewiring `origin`). The commits are `Verified` as `alice-agent[bot]`.
  3. An installation token for `alice/countersign` has no installation on `gfvioli/countersign`. The PR from `alice:<branch>` into `gfvioli/countersign` is opened by the agent if GitHub permits cross-fork PR creation with a fork installation token (**to verify, wave 4 `#20`**); otherwise `git agent-push` prints the exact `gh pr create --repo gfvioli/countersign --head alice:<branch>` command for Alice to run with her own login.
  4. On the first PR, upstream CI fails R1 with "unknown agent `alice-agent[bot]`". Alice (or a maintainer) opens a small PR adding `alice-agent[bot]` to `[agents] accepted_bots`. A maintainer reviews and merges it, explicitly vouching for her agent.
  5. CI now classifies every commit as Alice's agent's or Alice's. Gian approves and squash-merges.

### Failure modes

- **Agent ignores AGENTS.md or runs in an unsupported harness:**
  - It cannot sign as the human: there is no passphrase and no agent socket.
  - It cannot merge or push to the default branch: rulesets block it.
  - Unverified or unattributed commits fail the CI policy check.
  - What remains possible is noise: bad PRs, which humans reject.
- **Compromised agent token:**
  - Installation tokens are scoped to one repository and expire within an hour (0002).
  - The App has no Administration permission.
  - The blast radius is the PR branches of the repositories it is installed on.
- **Human lets an agent use their own key:** undetectable remotely. This is out of scope by design, and documented as a trust assumption in 0004.

### Resource bounds

The guard runs on every agent tool call: it parses one command, with no network access, and finishes in about 40 ms. The CI policy check verifies `pull_request.commits <= 250` on the PR metadata object (rejecting larger PRs, since GitHub's commit-list endpoint silently truncates at 250) and fetches the commits in 1–3 paginated list calls (`per_page=100`). Token minting makes two HTTPS calls and is cached per (identity, repository) until 5 minutes before expiry.

## Alternatives considered

- **Keep the personal setup and document it:** rejected. Other people would inherit Gian's identities as silent defaults (violating I4).
- **Rely on local enforcement only:** rejected. Hooks are opt-in, and harness coverage is partial (I5).
- **One shared bot for all contributors:** rejected. It breaks attribution between contributors, and other people's agents would need Gian's credentials.

## Implementation waves (after the ADRs are accepted)

| Wave | Contents | Notes |
| --- | --- | --- |
| 1 | Package skeleton (`pyproject`, `uv tool install`). Move the guard into `tools/countersign/` and remove personal defaults (identity config, generic credential protection, `gh`-login rule, L1 write-protection on guard/hook files). Neutral test fixtures. | Removes I4 violations before anyone else installs it; R16 temporarily keeps `GH_TOKEN=$(~/.local/bin/gh-app-token)` allowed alongside `countersign exec` until Wave 2 installs the shim |
| 2 | Identities: config file, `identity add human/agent` (manifest flow), scopes, `token`, `git-agent` and `git-agent-push` reading the config, `doctor` (identity part) | Replaces `gh-app-token` and `git setup-signing` |
| 3 | Distribution: `.countersign.toml`, lock file, `adopt`, `update` (managed blocks, `--from-source` self-sync), migration of the current repos | Then ledge-rs #186 adopts a tagged version |
| 4 | Enforcement on GitHub: black-box verification (`#20`) first, then CI policy workflow, `protect --plan/--apply`, human presence and `override` | Needs wave 2 (human identity); `#20` de-risks `protect` and `policy.py` before coding |
| 5 | TUI wizard (`init`), then the dashboard | Front end over waves 2–4 |

## References / Sources

| Source | Accessed | What it informed |
| --- | --- | --- |
| [About commit signature verification](https://docs.github.com/en/authentication/managing-commit-signature-verification/about-commit-signature-verification) | 2026-12-21 | Bot signatures require no custom author, committer or signature (I1) |
| [Making a GitHub App public or private](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/making-a-github-app-public-or-private) | 2026-12-21 | Private Apps install only on the owning account, so external contributors work from forks |
| [About rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets) | 2026-12-21 | Rulesets layer, and the most restrictive rule applies (I3) |
| Black-box: `git agent-push` on `guarapiche-labs/ledge-rs` PR 186 and `gfvioli/countersign` PR 1 | 2026-12-21 | API-created App commits report `verified: true, reason: valid` |
