# 0002: Identities, scopes and credentials

- **Status:** Draft
- **Date:** 2026-12-21
- **Modules:** `countersign.identity`, `countersign.github` (App JWT, tokens, manifest flow), `git-agent`, `git-agent-push`

## Problem & Scope

Each person needs exactly one **human identity**, and zero or more **agent identities**: one GitHub App per account or organization their agents work in. Each repository must resolve to exactly one agent identity, with no fallback to anyone's defaults ([0001](0001-overview-and-trust-model.md) I4).

Today this lives in `~/.local/bin/gh-app-token`, `git config agent.<owner>.*` and hard-coded fallbacks. This note replaces those with one configuration file, an explicit scope model ("which identity may push to which repositories"), and wizard-driven onboarding.

Out of scope: identities on forges other than GitHub, and storing private keys in OS keyrings.

## Design & Invariants

### Files and permissions

| Path (XDG defaults) | Contents | Mode | Agents may |
| --- | --- | --- | --- |
| `~/.config/countersign/config.toml` | Human and agent identities, scopes, preferences. No secrets. | `0600` | read; never write (guard) |
| `~/.config/countersign/credentials/<agent>/private-key.pem` | App private key | dir `0700`, file `0600` | nothing (guard blocks any access) |
| `~/.config/countersign/credentials/human/allowed_signers` | Human presence-proof trust anchor ([0005](0005-human-presence-and-overrides.md)) | dir `0700`, file `0600` | nothing (guard blocks any access) |
| `~/.cache/countersign/tokens/<agent>/<owner>__<repo>` | Cached installation token (`<expiry> <token>`) | dir `0700`, file `0600` | nothing (guard) |
| `~/.config/countersign/git/human.gitconfig` | Human signing settings (`gpg.format=ssh`, `gpg.ssh.allowedSignersFile`, `user.signingkey`, `commit.gpgsign=true`, `tag.gpgsign=true`), pulled in by one `[include]` line in the global git config | `0644` | read; never write (guard) |
| `~/.config/countersign/git/allowed_signers` | The human key for git's local `--show-signature` checks (noreply and `user.email` principals). Not the trust anchor. | `0644` | read; never write (guard) |
| `~/.local/state/countersign/` | Audit log and signed override files ([0005](0005-human-presence-and-overrides.md)) | dir `0700`, files `0600` | read/revoke overrides; never write directly (guard) |

The guard protects the **fixed credential roots** (`~/.config/countersign/credentials/`, `~/.cache/countersign/tokens/`, `~/.ssh/`, `~/.config/gh/`, and `~/.git-credentials`) against both reads and writes **without reading the config**, scanning every string value in non-shell tool arguments as well as shell commands. It also write-protects `~/.config/countersign/`, `~/.local/state/countersign/`, and the `uv tool` installation paths (`~/.local/share/uv/tools/countersign`, `~/.local/bin/{countersign,git-agent,git-agent-push}`). A tampered config therefore cannot remove protection. The config may only *add* protected paths (`[guard] extra_protected_paths`). Pre-countersign App credentials directories stay protected until `identity import` migrates them: the guard adds every `agent.<owner>.appdir` from the global git config (the legacy `gh-app-token` setup) to the protected paths.

Secret and token files (`private-key.pem`, cached tokens) are always created with `O_CREAT | O_EXCL` at mode `0600` inside a `0700` directory before writing bytes—never written under default `umask` and `chmod`ded after.

### Configuration model

```toml
version = 1

[human]
github_login = "alice"
name = "Alice Example"
email = "1000002+alice@users.noreply.github.com"
signing_key = "~/.ssh/id_ed25519_signing.pub"   # private key next to it, passphrase-protected

[[agent]]
name = "personal"                  # local handle, also the credentials directory name
app_owner = "alice"                # account that owns the App (user or organization)
app_id = 1000003
app_slug = "alice-agent"
bot_user_id = 1000004              # looked up once, at `identity add`
scopes = ["alice/*"]

[[agent]]
name = "acme"
app_owner = "acme"
app_id = 0                         # filled in by `identity add` / `identity import`
app_slug = "acme-alice-agent"
bot_user_id = 1000005
scopes = ["acme/widgets"]

[guard]
extra_protected_paths = ["~/.config/alice-agent-legacy"]   # pre-countersign credentials, until migrated
```

- The git identity is derived, never typed:
  - name: `<app_slug>[bot]`
  - email: `<bot_user_id>+<app_slug>[bot]@users.noreply.github.com`
- **Scopes** are either `owner/*` or `owner/repo`; other wildcards are rejected.
  - A scope's owner must equal `app_owner`, because a private App can only be installed on the account that owns it.
  - Public Apps are allowed, with a `doctor` warning.

### Resolving the identity for a repository

1. Determine the target `owner/repo`, from `--repo`, an explicit `<remote>` argument (`git agent-push <remote>`), or Git's effective push remote (`branch.<name>.pushRemote` → `remote.pushDefault` → `origin`). Checking the push remote first makes fork clones created by `gh repo fork` (where `origin` points upstream and the contributor's fork is `pushDefault`) resolve to the fork's App without rewiring remotes. GitHub owners and names are compared case-insensitively.
2. Collect the agents whose scopes match. An exact `owner/repo` beats `owner/*`.
3. Exactly one match at the highest specificity is used. **Zero matches** gives "no agent identity is allowed to work on owner/repo; run `countersign identity scope add`". **Two or more** gives an "ambiguous" error. Neither case falls back to anything.

`git agent`, `git agent-push`, `countersign token` and `countersign exec` all use this one resolver. The repo-side `.countersign.toml` may further restrict which bots are accepted on PRs ([0004](0004-enforcement-layers.md)). It never grants anything locally.

`git agent` and `git agent-push` enforce three invariants on top of the resolver:
- **Exact bot authorship on push:** `git agent-push` verifies that every unsigned commit in the branch range has an author email equal to **the resolved agent identity's derived bot email** (not merely any `*[bot]@*`), so one contributor's agent rebasing a shared branch never silently re-authors another contributor's bot commits.
- **Fork-aware base refs:** `git agent-push --base` accepts either `<branch>` (resolved on the push remote, falling back to `upstream/<branch>` when `upstream` exists and `<push-remote>/<branch>` is behind or missing) or an explicit `<remote>/<branch>` such as `--base upstream/main`. If the pushed remote is a fork and cross-repo PR creation via the fork installation token is not permitted, `git agent-push` prints the ready-to-run `gh pr create` command for the human contributor.
- **Linear feature branches:** `git agent` rejects non-`--ff-only` `merge` and non-`--rebase`/`--ff-only` `pull` up front ("feature branches stay linear; run `git agent rebase`"), matching `git agent-push`'s single-parent commit requirement.

### Tokens

- `countersign token [--repo owner/repo]`:
  1. Builds an App JWT: RS256, `iat = now - 60 s`, `exp = now + 9 min`. To keep the package free of third-party crypto dependencies ([0003](0003-distribution-and-updates.md)), `countersign.github` signs the ASCII `header.payload` via `openssl dgst -sha256 -sign <private-key.pem>` with the signing input passed on `stdin` (so key material never enters `argv` or Python tracebacks). `init` and `doctor` verify `openssl` is available on `PATH`.
  2. Calls `GET /repos/{owner}/{repo}/installation`.
  3. Calls `POST /app/installations/{id}/access_tokens` with `repositories: [repo]`, so **the token only works on that one repository**. It may also narrow `permissions`.
- Tokens are cached per (agent, lowercased `owner__repo`, split on the first `__` since GitHub owners cannot contain `_`) until 5 minutes before expiry. Cache writes are atomic (`0600` temporary file in the `0700` cache directory, then `rename`). Two processes minting at once is harmless: the last write wins.
- `countersign exec [--repo …] -- <cmd…>` runs a command with `GH_TOKEN` and `GITHUB_TOKEN` set, and is the preferred form for agents. On any failure it aborts **before** running the command. That closes the hole where an empty `GH_TOKEN=$(…)` made `gh` fall back to the human's login.
- `countersign token` prints the token only on success. On failure it exits non-zero and prints the invalid placeholder `countersign-token-failed` for the inline form.

### Onboarding an agent: `countersign identity add agent <name> --owner <account>`

This is a human-only command ([0005](0005-human-presence-and-overrides.md)). It uses GitHub's **App manifest flow**, so nobody copies IDs or key files by hand:

1. Start a loopback HTTP server on `127.0.0.1:<random port>`, with a random `state` (32 bytes).
2. Open the browser on a local page that auto-submits the manifest:
   - to `https://github.com/settings/apps/new?state=…` for a personal owner;
   - to `https://github.com/organizations/<org>/settings/apps/new?state=…` for an organization owner.
3. The manifest contains:
   - `name`: editable, defaulting to `<owner>-agent`;
   - `public: false`;
   - `hook_attributes.active: false`;
   - `redirect_url`: the loopback callback;
   - `default_events: []`;
   - `default_permissions`: `contents: write`, `pull_requests: write`, `issues: write`, `workflows: write`, `actions: read`, `checks: read`, `statuses: read`, `metadata: read`. **No `administration`.** (`workflows: write` allows agents to maintain CI workflows and open `countersign update` PRs; [0004](0004-enforcement-layers.md) pairs this with read-only default `GITHUB_TOKEN` permissions and Environment-scoped release secrets so branch workflow edits cannot escalate privileges or read release tokens.)
4. The human clicks **Create GitHub App**. The callback checks `state` and exchanges `code` via `POST /app-manifests/{code}/conversions`.
5. Write `pem` straight to `credentials/<name>/private-key.pem` with mode `0600`. The key is never printed or logged. Discard the client and webhook secrets.
6. Look up `GET /users/<slug>[bot]` to get `bot_user_id`.
7. Write the `[[agent]]` entry, then open `https://github.com/apps/<slug>/installations/new` so the human picks the repositories.
8. Run `countersign doctor --identity <name>`.

If no browser is available, the command prints the URL and accepts the pasted redirect URL; its `state` is checked like the loopback callback's. Scopes default to `<owner>/*` (`--scope` narrows them). `identity remove <agent>` deletes the config entry, key and cached tokens, and reminds the human that the App itself still exists on GitHub.

### Scopes vs. installations: who can push where

- **Scopes** (local policy) say where this machine *will* use an identity. **Installations** (on GitHub) say where the App *can* act. Both must allow a repository.
- `countersign identity list` prints one table: agent, scopes, the repositories the App is actually installed on, and the mismatches.
- `countersign identity scope add|remove <agent> <scope>` edits local policy, and is human-only.
- `countersign identity grant <agent> <owner/repo>` adds the repository to the App's installation, then to the scopes. It is human-only and uses the human's own `gh` login, because the App cannot extend its own installation. If the API call is not permitted, it opens the installation settings page instead.

### Human identity: `countersign identity add human`

- Detects an existing signing setup, or creates `~/.ssh/id_ed25519_signing` with `ssh-keygen -a 100`. **It refuses an empty passphrase**: it checks that `ssh-keygen -y -P ""` fails.
- Registers the key on GitHub as a *signing* key with the human's `gh` login.
- Writes `allowed_signers` and `human.gitconfig`.
- Replaces `git setup-signing`, with no hard-coded email: the email comes from the human's GitHub account (noreply) or from a prompt.

### `doctor` checks (identity part)

- The config parses.
- Credential directories and files have the right modes, and every key is present.
- The App JWT authenticates (`GET /app`), and `app_id` and `slug` match.
- `bot_user_id` matches `GET /users/<slug>[bot]`.
- Installations and scopes agree.
- A token can be minted for the current repository, and `git agent` would commit with the expected bot.
- The human key is passphrase-protected and registered as a signing key (`GET /users/<login>/ssh_signing_keys`), `allowed_signers` contains it, and `commit.gpgsign` is on.

### Migration from the baseline

`countersign identity import` (human-only):
1. Establishes the human identity: the first-run bootstrap of `identity add human` when no trust anchor exists (design 0005), otherwise a presence proof.
2. Reads the legacy `agent.<owner>.name|email|appdir` settings from the global git config, following includes. The App slug and bot user ID come from the bot's name and noreply email, and the App ID from `<appdir>/app-id`.
3. For each owner, checks that `<appdir>/private-key.pem` authenticates as that App (`GET /app`: same ID and slug), then moves it into `credentials/<name>/` without printing it. A key for another App is not imported.
4. Writes the `[[agent]]` entries (name derived from the owner, scope `<owner>/*`) after each successful key, so a later failure keeps earlier imports. Re-running skips Apps that are already configured.
5. Replaces `~/.local/bin/gh-app-token` with a shim that calls `countersign token [--repo <owner/repo>]`, and keeps the old script as `gh-app-token.legacy`.

The legacy git settings stay in place: the guard keeps protecting every `agent.<owner>.appdir` until those directories are deleted by hand. `git agent` and `git agent-push` never read them: without a countersign config they refuse to run (#41 removed the transitional fallbacks).

### Failure modes

| Failure | Behavior |
| --- | --- |
| Clock skew larger than 60 s | The JWT is rejected; the error names the clock |
| App not installed on the repository (404) | "`<slug>` is not installed on owner/repo; run `countersign identity grant`" |
| Key revoked or rotated on GitHub | 401 on `/app`. `identity rotate-key <agent>` (human-only) opens the App's settings page, because GitHub has no API to create App private keys; `rotate-key <agent> --from <downloaded.pem>` then checks that the new key authenticates as the same App ID (`GET /app`), moves it into the credentials root without printing it, deletes the download and clears that agent's token cache |
| Rate limit (403/429) | Error with the reset time; no retry loop |
| Token cache unreadable or corrupt | Ignore it and mint a new token |

## Alternatives considered

- **Keep identities in git config** (`agent.<owner>.*`). Rejected: git config can't express lists of scopes or per-identity metadata cleanly, and an agent can change it with an ordinary `git config` command.
- **Fine-grained personal access tokens for agents.** Rejected: commits would be attributed to the human, which breaks I1.
- **One App installed on several accounts** (made public). Rejected as the default: it widens who can install it, and blurs per-owner identities. It is still supported, with a warning.
- **Storing keys in the OS keyring.** Deferred; files plus the guard are enough for v0.1, and work headless.

## References / Sources

| Source | Accessed | What it informed |
| --- | --- | --- |
| [Registering a GitHub App from a manifest](https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest) | 2026-12-21 | Manifest parameters, `state`, the user/org URLs, `POST /app-manifests/{code}/conversions` |
| [REST API endpoints for GitHub Apps](https://docs.github.com/en/rest/apps/apps) | 2026-12-21 | Installation tokens can be limited to specific `repositories` and `permissions` |
| [Making a GitHub App public or private](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/making-a-github-app-public-or-private) | 2026-12-21 | A private App installs only on its owner's account, so a scope's owner must equal `app_owner` |
| [About commit signature verification](https://docs.github.com/en/authentication/managing-commit-signature-verification/about-commit-signature-verification) | 2026-12-21 | Bot signatures need API commits without custom author or committer |
| Black-box: the token helper on the two installations used on 2026-12-21 | 2026-12-21 | Per-repository installation lookup, and the empty-`GH_TOKEN` fallback to the human's login |
