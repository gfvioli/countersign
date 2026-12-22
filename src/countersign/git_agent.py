"""Run a commit-creating git subcommand under the agent's bot identity, never the human's.

    git agent commit -m "feat(core): ..."     # same as `git agent-commit -m ...`
    git agent rebase origin/main              # then `git agent-push --force-with-lease`
    git agent cherry-pick <sha>
    git agent revert <sha>
    git agent merge --no-ff <branch> | git agent pull | git agent am < patch
    git agent rebase --continue | --abort | --skip

Every commit this creates or rewrites gets the bot as committer and NO signature:
  - commit.gpgsign / tag.gpgsign are forced off, user.signingkey is blanked, and the gpg / ssh /
    x509 signing programs are replaced by `false`, so even an explicit `-S` / `--gpg-sign` fails
    instead of prompting for (or using) the human's key;
  - SSH_AUTH_SOCK is cleared so ssh-agent can never be asked for a signature.
`-c` settings propagate to child git processes (pull -> rebase/merge, rebase --exec, ...).
Rebase/cherry-pick keep the ORIGINAL author; `git agent-push` refuses to re-sign non-bot-authored
commits, so a human's commits on an agent-rebased branch must be re-signed by the human.
GitHub signs the bot's commits on push (`git agent-push`).

Identity resolution (until the wave 2 identity config, design 0002), by precedence:
$AGENT_GIT_NAME/$AGENT_GIT_EMAIL > git config agent.<owner>.name/email (owner of the `origin`
remote, lowercase) > agent.name/email. There is no built-in default: without an identity,
`git agent` refuses to run rather than guess whose bot it is.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

SUBCOMMANDS = ("commit", "rebase", "cherry-pick", "revert", "merge", "pull", "am")
SIGNOFF_SUBCOMMANDS = ("commit", "revert", "cherry-pick")
SEQUENCER_CONTROL = ("--continue", "--abort", "--skip", "--quit")
IDENTITY_ENV = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


_OWNER_RE = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+)/")

USAGE = "usage: git agent <commit|rebase|cherry-pick|revert|merge|pull|am> [args...]"


def _git_config(key: str) -> str:
    res = subprocess.run(["git", "config", "--get", key], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def origin_owner() -> str:
    res = subprocess.run(
        ["git", "remote", "get-url", "origin"], capture_output=True, text=True, check=False
    )
    m = _OWNER_RE.match(res.stdout.strip()) if res.returncode == 0 else None
    return m.group(1).lower() if m else ""


NO_IDENTITY = (
    "git agent: no agent identity is configured for this repository. Set one in git config\n"
    "(the bot's name and noreply email come from its GitHub App, see README.md):\n"
    "  git config --global agent.<owner>.name  '<app-slug>[bot]'\n"
    "  git config --global agent.<owner>.email '<bot-user-id>+<app-slug>[bot]@users.noreply.github.com'"
)


def bot_identity() -> tuple[str, str] | None:
    owner = origin_owner()
    name = _git_config(f"agent.{owner}.name") if owner else ""
    email = _git_config(f"agent.{owner}.email") if owner else ""
    name = os.environ.get("AGENT_GIT_NAME") or name or _git_config("agent.name")
    email = os.environ.get("AGENT_GIT_EMAIL") or email or _git_config("agent.email")
    if not name or not email:
        return None
    return name, email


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
        return 2
    sub, args = argv[0], argv[1:]
    if sub not in SUBCOMMANDS:
        print(
            f"git agent: '{sub}' is not a commit-creating subcommand (push with 'git agent-push').",
            file=sys.stderr,
        )
        print(USAGE, file=sys.stderr)
        return 2

    identity = bot_identity()
    if identity is None:
        print(NO_IDENTITY, file=sys.stderr)
        return 2
    name, email = identity
    # Identity comes only from the -c settings, never from inherited environment overrides.
    env = {k: v for k, v in os.environ.items() if k not in IDENTITY_ENV}
    env["SSH_AUTH_SOCK"] = ""
    cmd = build_command(sub, args, name, email)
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
