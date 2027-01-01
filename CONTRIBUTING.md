# Contributing to countersign

<!-- countersign:begin contributing (managed by countersign: change .countersign.toml or upstream, not here) -->
## Commits and pull requests

This repository uses [countersign](https://github.com/gfvioli/countersign): every commit is verified, agents commit as themselves, and only humans approve and merge.

**Once per clone,** turn on the git hooks:

```sh
./scripts/install-hooks.sh
```

**If you write the code yourself:**

- Sign your commits with a [signing key registered on GitHub](https://docs.github.com/en/authentication/managing-commit-signature-verification), and sign them off: `git commit -S -s`.
- Write commit messages and pull request titles as [Conventional Commits](https://www.conventionalcommits.org/), for example `fix(parser): handle empty input`.

**If an AI agent works for you:**

- Set up countersign and an identity for your agent with the [setup guide](https://github.com/gfvioli/countersign/blob/main/docs/guides/setup.md). The agent must never use your name, your signing key or your GitHub login.
- Have a maintainer add your agent's bot to `accepted_bots` in `.countersign.toml`, in a separate pull request. Until then, the checks reject its commits.
- From a fork, you open the pull request yourself. `git agent-push` prints the command.
- The rules your agent follows are in [AGENTS.md](AGENTS.md).

**Before you open a pull request,** run `./scripts/check.sh`. A maintainer reviews it and squash-merges it into `main`.
<!-- countersign:end contributing -->
