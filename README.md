# countersign

**Let AI agents work on your GitHub repositories without losing track of who did what, or who decides.**

- **Agents commit as themselves.** Each agent uses its own GitHub App, so its commits show up as `your-agent[bot]` and are `Verified`. They never use your name or your signing key.
- **Only humans approve and merge.** Agents open pull requests; you countersign them.
- **A guard stops mistakes early.** It checks an agent's tool calls in Claude Code, pi and Antigravity, and blocks merging, pushing to `main`, reading credentials and similar actions. If it cannot run, the call is blocked.

countersign is in development. The local parts work today; applying GitHub rulesets with one command (`countersign protect`) is [not built yet](https://github.com/gfvioli/countersign/issues/4).

## Quick start

You need [`uv`](https://docs.astral.sh/uv/), `git`, OpenSSH and the [GitHub CLI](https://cli.github.com) logged in as you.

```sh
uv tool install git+https://github.com/gfvioli/countersign

# Once per machine, in your own terminal
countersign identity add human
countersign identity add agent personal --owner <your-github-login>

# In each repository, on a branch
countersign adopt
countersign doctor
```

The [setup guide](docs/guides/setup.md) explains each step, including how to contribute from a fork.

## Commands

| Command | What it does |
| --- | --- |
| `countersign identity` | Set up and manage your identity and your agents' (`list` shows them) |
| `countersign adopt` | Add countersign's files to a repository |
| `countersign update`, `status`, `eject` | Bring those files to the installed version, show differences, or take one over as your own |
| `countersign doctor` | Check tools, keys, Apps and the current repository |
| `countersign override` | Relax one guard rule for a limited time, signed with your key |
| `countersign exec -- <command>` | Run a command such as `gh` with the agent's token |
| `git agent <commit\|rebase\|…>` | Create commits as the agent's bot |
| `git agent-push` | Push the agent's commits so that GitHub signs them |

`countersign guard rules` lists what the guard blocks, and `countersign guard paths` lists what it protects.

Some commands are **human-only**: they ask for your signing key's passphrase in a real terminal, and the guard stops agents from running them.

## What it adds to a repository

| Path | Purpose |
| --- | --- |
| `.countersign.toml`, `.countersign.lock` | Your settings, and a record of the files countersign manages |
| `AGENTS.md` (one marked section), `CLAUDE.md` | The working rules agents read |
| `tools/countersign/`, `.claude/`, `.pi/`, `.agents/` | The guard and its connection to each agent tool |
| `.githooks/` | Checks for sign-offs, commit messages and pushes to `main` |
| `CONTRIBUTING.md` (one marked section) | How people and their agents contribute |
| `.github/CODEOWNERS` (one marked section) | Requires review from human maintainers |
| `.github/workflows/` | Policy checks on every pull request, and marking architecture decisions as accepted once a maintainer approves them |
| `docs/`, `scripts/check.sh` | Starting points that are yours to change |

## Documentation

- [Setup guide](docs/guides/setup.md)
- [Releasing countersign](docs/guides/releasing.md)
- [Design notes](docs/design/README.md), starting with the [overview and trust model](docs/design/0001-overview-and-trust-model.md)
- [Decisions](docs/adr/README.md)
- [Project status](docs/status.md)

## Developing countersign

See [CONTRIBUTING.md](CONTRIBUTING.md). The rules agents follow are in [AGENTS.md](AGENTS.md).

Licensed under the [Apache License 2.0](LICENSE).
