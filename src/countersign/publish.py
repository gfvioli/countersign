"""`countersign update --branch` and `--open-pr` (design 0003, #54): the update on its own branch, and
from there to a pull request.

The caller says who is acting; it is never guessed. `--open-pr` acts as the agent: `git agent commit`,
`git agent-push` and the agent's token. With `--as-human` it uses the human's signed commit, push and
`gh` login; that is human-only (presence proof, and the guard blocks agents from using it). So the
default can never use a human's key.

Every step stops the flow on failure and leaves the branch as it is, so nothing is lost.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from countersign import update
from countersign.git_agent import IdentityError, resolve_bot
from countersign.git_agent_push import AgentPushError, resolve_base_ref
from countersign.identity import push_remote
from countersign.project import ProjectConfigError, load_project

_CLI = "import sys; from countersign.cli import main; sys.exit(main(sys.argv[1:]))"


class PublishError(Exception):
    """A step failed; the message says which one and what state the repository is in."""


def _git(root: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise PublishError(f"git {args[0]} failed: {res.stderr.strip()}")
    return res.stdout.strip()


def _current(root: Path) -> str:
    """The checked-out branch, or the commit when HEAD is detached."""
    res = subprocess.run(["git", "-C", str(root), "symbolic-ref", "--quiet", "--short", "HEAD"],
                         capture_output=True, text=True, check=False)
    return res.stdout.strip() or _git(root, "rev-parse", "HEAD")


def start_branch(root: Path, version: str) -> tuple[str, str]:
    """Create `countersign/update-<version>` from the up-to-date default branch and switch to it.
    Returns (branch, what was checked out before)."""
    if _git(root, "status", "--porcelain"):
        raise PublishError("the working tree is not clean; commit or stash first")
    branch = f"countersign/update-{version}"
    if subprocess.run(["git", "-C", str(root), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                      check=False).returncode == 0:
        raise PublishError(f"the branch {branch} already exists; finish that update, or delete the branch first")
    try:
        base = resolve_base_ref(push_remote(cwd=str(root)), load_project(root).default_branch)
    except (AgentPushError, ProjectConfigError) as exc:
        raise PublishError(str(exc)) from None
    before = _current(root)
    _git(root, "switch", "--quiet", "--no-track", "-c", branch, base)
    return branch, before


def drop_branch(root: Path, branch: str, before: str) -> None:
    """Undo `start_branch` when the update wrote nothing."""
    detach = [] if subprocess.run(["git", "-C", str(root), "show-ref", "--verify", "--quiet", f"refs/heads/{before}"],
                                  check=False).returncode == 0 else ["--detach"]
    _git(root, "switch", "--quiet", *detach, before)
    _git(root, "branch", "--quiet", "-D", branch)


def check_agent(root: Path) -> None:
    """Fail before anything is written when no agent identity covers this repository."""
    try:
        resolve_bot(cwd=str(root))
    except IdentityError as exc:
        raise PublishError(str(exc)) from None


def pr_body(result: update.UpdateResult) -> str:
    rows = [f"- `{c.path}`{f' (block `{c.block}`)' if c.block else ''}: {c.status}"
            for c in result.changes if c.status in ("create", "update", "remove")]
    return "\n".join([
        "## Summary", "",
        f"Updates the files countersign manages from {result.old_version} to {result.new_version}, with "
        "`countersign update --open-pr`.", "",
        "## Changes", "", *(rows or ["Only the recorded version changes."]), "",
        "## Decisions made", "", "None. The content is the unmodified output of `countersign update`.", ""])


def _run(cmd: list[str], root: Path, env: dict[str, str]) -> int:
    sys.stdout.flush()
    try:
        return subprocess.run(cmd, cwd=root, env=env, check=False).returncode
    except OSError as exc:
        print(f"countersign: cannot run {cmd[0]}: {exc.strerror}", file=sys.stderr)
        return 127


def open_pr(root: Path, result: update.UpdateResult, branch: str, as_human: bool,
            run: Callable[[list[str], Path, dict[str, str]], int] = _run) -> None:
    title = f"chore(countersign): update to {result.new_version}"
    default = load_project(root).default_branch
    _git(root, "--literal-pathspecs", "add", "-A", "--", *result.written)
    env = dict(os.environ)
    with tempfile.TemporaryDirectory() as tmp:
        body = Path(tmp, "pr.md")
        body.write_text(pr_body(result), encoding="utf-8")
        create = ["gh", "pr", "create", "--base", default, "--head", branch, "--title", title, "--body-file", str(body)]
        if as_human:
            # The human's own login, never a token left in the environment.
            env = {k: v for k, v in env.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
            steps = [("commit", ["git", "commit", "--quiet", "-s", "-S", "-m", title]),
                     ("push", ["git", "push", "--quiet", "-u", push_remote(cwd=str(root)), branch]),
                     ("pull request", create)]
        else:
            py = sys.executable
            steps = [("commit", [py, "-m", "countersign.git_agent", "commit", "--quiet", "-m", title]),
                     ("push", [py, "-m", "countersign.git_agent_push", "--base", default]),
                     ("pull request", [py, "-c", _CLI, "exec", "--", *create])]
        done: list[str] = []
        for name, cmd in steps:
            if run(cmd, root, env) != 0:
                state = f"done so far: {', '.join(done)}" if done else "the changes are staged, nothing is committed"
                raise PublishError(f"the {name} step failed on branch {branch} ({state}). Fix the problem above and "
                                   "finish by hand.")
            done.append(name)
