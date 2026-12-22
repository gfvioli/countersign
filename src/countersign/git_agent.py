"""Run a commit-creating git subcommand under the agent's bot identity, never the human's.

    git agent commit -m "feat(core): ..."     # same as `git agent-commit -m ...`
    git agent rebase origin/main              # then `git agent-push --force-with-lease`
    git agent cherry-pick <sha>
    git agent revert <sha>
    git agent merge --ff-only <ref> | git agent pull --rebase | git agent am < patch
    git agent rebase --continue | --abort | --skip

Every commit this creates or rewrites gets the bot as committer and NO signature:
  - commit.gpgsign / tag.gpgsign are forced off, user.signingkey is blanked, and the gpg / ssh /
    x509 signing programs are replaced by `false`, so even an explicit `-S` / `--gpg-sign` fails
    instead of prompting for (or using) the human's key;
  - SSH_AUTH_SOCK is cleared so ssh-agent can never be asked for a signature.
`-c` settings propagate to child git processes (pull -> rebase/merge, rebase --exec, ...).
Rebase/cherry-pick keep the ORIGINAL author; `git agent-push` refuses to re-sign commits not
authored by the resolved bot, so a human's commits on an agent-rebased branch must be re-signed by
the human. GitHub signs the bot's commits on push (`git agent-push`).

Feature branches stay linear (`git agent-push` publishes single-parent commits only): `merge` is
allowed only as `--ff-only` (or `--abort`/`--quit`), and `pull` only with `--rebase` or `--ff-only`.

Identity (design 0002): the countersign identity resolver picks the one agent whose scope covers
the repository of Git's effective push remote; the bot's git name and email are derived from its
GitHub App. Until `countersign identity import` migrates a machine (#14), and only while no
countersign config exists, the legacy `agent.<owner>.name/email` git settings are used, with a
warning. There is never a built-in default.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass

from countersign import config as cs_config
from countersign import identity as cs_identity

SUBCOMMANDS = ("commit", "rebase", "cherry-pick", "revert", "merge", "pull", "am")
SIGNOFF_SUBCOMMANDS = ("commit", "revert", "cherry-pick")
SEQUENCER_CONTROL = ("--continue", "--abort", "--skip", "--quit")
IDENTITY_ENV = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")

USAGE = "usage: git agent <commit|rebase|cherry-pick|revert|merge|pull|am> [args...]"
EXIT_ERROR, EXIT_USAGE, EXIT_POLICY = 1, 2, 3

LEGACY_WARNING = (
    "git agent: using the legacy agent.<owner>.* git config identity; a human migrates it with "
    "`countersign identity import`."
)


class IdentityError(Exception):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BotIdentity:
    name: str
    email: str
    target: cs_identity.Target | None
    agent: cs_config.Agent | None  # None for the legacy git-config identity

    @property
    def legacy(self) -> bool:
        return self.agent is None


def _git_config(key: str) -> str:
    res = subprocess.run(["git", "config", "--get", key], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def _legacy_identity(target: cs_identity.Target | None) -> BotIdentity:
    owner = target.owner.lower() if target else ""
    name = _git_config(f"agent.{owner}.name") if owner else ""
    email = _git_config(f"agent.{owner}.email") if owner else ""
    if not name or not email:
        where = f" for {target}" if target else ""
        raise IdentityError(
            f"no agent identity is configured{where}. A human sets one up with "
            "`countersign identity add agent` (or `countersign identity import` for a legacy setup).",
            EXIT_POLICY,
        )
    return BotIdentity(name, email, target, None)


def resolve_bot(remote: str | None = None, cwd: str | None = None) -> BotIdentity:
    """The bot identity for the repository of `remote` (default: Git's effective push remote)."""
    paths = cs_config.default_paths()
    if not paths.config_file.exists():
        try:
            target = cs_identity.current_target(remote=remote, cwd=cwd)
        except cs_identity.TargetError:
            target = None
        return _legacy_identity(target)
    try:
        cfg = cs_config.load_config(paths)
        target = cs_identity.current_target(remote=remote, cwd=cwd)
        agent = cs_identity.resolve(cfg, target)
    except cs_config.ConfigError as exc:
        raise IdentityError(str(exc), EXIT_ERROR) from None
    except cs_identity.TargetError as exc:
        raise IdentityError(str(exc), EXIT_USAGE) from None
    except cs_identity.ResolveError as exc:
        raise IdentityError(str(exc), EXIT_POLICY) from None
    return BotIdentity(agent.git_name, agent.git_email, target, agent)


def linearity_error(sub: str, args: list[str]) -> str | None:
    """Feature branches stay linear: no merge commits from `merge` or `pull`."""
    if sub == "merge" and not any(a in ("--ff-only", "--abort", "--quit") for a in args):
        return "git agent merge creates a merge commit; feature branches stay linear. Use " \
               "`git agent rebase <ref>`, or `git agent merge --ff-only <ref>`."
    if sub == "pull" and not any(a in ("--ff-only", "--rebase", "-r") or a.startswith("--rebase=") for a in args):
        return "git agent pull may create a merge commit; feature branches stay linear. Use " \
               "`git agent pull --rebase` or `git pull --ff-only`."
    return None


def build_command(sub: str, args: list[str], name: str, email: str) -> list[str]:
    signoff = sub in SIGNOFF_SUBCOMMANDS and not any(a in SEQUENCER_CONTROL for a in args)
    return [
        "git",
        "-c", f"user.name={name}",
        "-c", f"user.email={email}",
        "-c", "user.signingkey=",
        "-c", "commit.gpgsign=false",
        "-c", "tag.gpgsign=false",
        "-c", "gpg.program=false",
        "-c", "gpg.ssh.program=false",
        "-c", "gpg.x509.program=false",
        sub,
        *(["-s"] if signoff else []),
        *args,
    ]  # fmt: skip


def run(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE, file=sys.stderr)
        return EXIT_USAGE
    sub, args = argv[0], argv[1:]
    if sub not in SUBCOMMANDS:
        print(
            f"git agent: '{sub}' is not a commit-creating subcommand (push with 'git agent-push').",
            file=sys.stderr,
        )
        print(USAGE, file=sys.stderr)
        return EXIT_USAGE
    problem = linearity_error(sub, args)
    if problem:
        print(f"git agent: {problem}", file=sys.stderr)
        return EXIT_POLICY

    try:
        bot = resolve_bot()
    except IdentityError as exc:
        print(f"git agent: {exc}", file=sys.stderr)
        return exc.code
    if bot.legacy:
        print(LEGACY_WARNING, file=sys.stderr)
    # Identity comes only from the -c settings, never from inherited environment overrides.
    env = {k: v for k, v in os.environ.items() if k not in IDENTITY_ENV}
    env["SSH_AUTH_SOCK"] = ""
    cmd = build_command(sub, args, bot.name, bot.email)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execvpe("git", cmd, env)
    return 127  # unreachable: execvpe replaces the process or raises


def main() -> int:
    return run(sys.argv[1:])


def main_commit() -> int:
    """`git agent-commit` is an alias for `git agent commit`."""
    return run(["commit", *sys.argv[1:]])


if __name__ == "__main__":
    sys.exit(main())
