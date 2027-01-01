# Setting up countersign

Do steps 1–3 once per machine and step 4 once per repository. Run everything in your own terminal: steps 2 and 3 are human-only, so an agent cannot do them for you.

## 1. Install

You need [`uv`](https://docs.astral.sh/uv/), `git`, OpenSSH (`ssh-keygen`) and the [GitHub CLI](https://cli.github.com), logged in as you (`gh auth login`).

```sh
uv tool install git+https://github.com/gfvioli/countersign          # add @<tag> to pin a release
```

To upgrade, add `--reinstall`. Restart your agent sessions afterwards.

## 2. Your identity

```sh
countersign identity add human
countersign presence check        # optional: test the passphrase prompt
```

This finds or creates a passphrase-protected SSH signing key, registers it on GitHub as a signing key, and turns on commit signing in git. The passphrase is what proves that a human is present, so never give it to an agent.

**Moving from an older setup** with `agent.<owner>.*` git settings? Run `countersign identity import` instead of steps 2 and 3.

## 3. Your agent's identity

```sh
countersign identity add agent personal --owner <your-github-login>
```

Your browser opens so that you can create a GitHub App with only the permissions an agent needs. countersign stores its key without showing it, then GitHub asks which repositories the App may use. The agent then commits as `<app-name>[bot]`.

- `personal` is a local name; choose any.
- By default, the identity is used for every repository of `--owner`. Use `--scope OWNER/REPO` to narrow that.
- For an organization, use `--owner <organization>`. You need permission to create Apps there.

Check the result:

```sh
countersign identity list
countersign doctor
```

If the App is not installed on a repository yet, run `countersign identity grant personal OWNER/REPO`.

## 4. A repository

```sh
git switch -c chore/adopt-countersign
countersign adopt --dry-run       # see what would be written
countersign adopt
```

If a file already exists with different content, nothing is written until you choose:

- `--adopt-existing` keeps your files, and countersign leaves them alone from then on;
- `--overwrite` replaces them with countersign's.

Review the changes, then commit them and open a pull request. Check that `.countersign.toml` lists the right `maintainers` (humans who approve) and `accepted_bots` (agents whose commits are accepted).

**Everyone who clones the repository** runs `./scripts/install-hooks.sh` once to turn on the git hooks.

**Protect `main` on GitHub.** `countersign protect` will do this, but it is [not built yet](https://github.com/gfvioli/countersign/issues/4). Until then, add a ruleset for `main` in the repository settings that requires a pull request, a code owner's approval and signed commits, and allow squash merging only.

## How an agent works

```sh
git switch -c feat/something
git agent commit -m "feat: something"
git agent-push
countersign exec -- gh pr create --title "feat: something" --body-file pr.md
```

You review, approve and squash-merge. The agent cannot do any of those.

If the guard blocks something you do want, either do it yourself or relax that one rule for a while:

```sh
countersign override <rule> --for 30m --reason "why"
```

Rules that protect credentials, the guard itself and human-only commands can never be relaxed.

## Contributing from a fork

An App can only be installed on repositories of the account that owns it, unless it is public. So if you contribute to someone else's repository, your agent works from your fork. For example, Alice contributes to `gfvioli/countersign` with her agent `alice-agent`:

1. Alice forks the repository to `alice/countersign`. Her App is installed there, because she created it with `--owner alice`.
2. In a clone of the fork, with the original as the `upstream` remote, her agent uses `git agent commit` and `git agent-push`. The commits are `Verified` as `alice-agent[bot]`.
3. Alice opens the pull request with the command that `git agent-push` prints. Whether her agent can open it itself is [still being tested](https://github.com/gfvioli/countersign/issues/20).
4. Before her agent's commits are accepted, a maintainer adds `alice-agent[bot]` to `accepted_bots` in `.countersign.toml`, in a separate pull request.

## Keeping up to date

```sh
uv tool install --reinstall git+https://github.com/gfvioli/countersign
countersign status                # what differs, and what an update would change
countersign update --open-pr      # with no uncommitted changes
```

`--open-pr` creates a branch, commits, pushes and opens the pull request as your agent. Add `--as-human` to do it as yourself, or leave out `--open-pr` to only change the files on your current branch.

`update` replaces the files countersign manages and keeps any you changed, listing them for you. To take a file over for good, run `countersign eject <path>`.

## If something is wrong

Run `countersign doctor`. It checks tools, keys, Apps and the repository, and suggests a fix for each problem.
