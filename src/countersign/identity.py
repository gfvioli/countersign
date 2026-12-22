"""Which agent identity may act on a repository (design 0002, "Resolving the identity").

One resolver serves `countersign token`, `countersign exec` and, from #10, `git agent` and
`git agent-push`. It never falls back: zero or several matching identities are errors.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

from countersign.config import Agent, Config

_REMOTE_RE = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"
)
_REPO_ARG_RE = re.compile(r"^([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)$")


class ResolveError(Exception):
    """No single identity is allowed to act on the repository (exit code 3, policy refusal)."""


class TargetError(Exception):
    """The target repository could not be determined (exit code 2, usage error)."""


@dataclass(frozen=True)
class Target:
    owner: str
    repo: str

    def __str__(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def cache_key(self) -> str:
        # GitHub owners cannot contain `_`, so the first `__` always splits owner from repo.
        return f"{self.owner.lower()}__{self.repo.lower()}"


def parse_repo_arg(text: str) -> Target:
    m = _REPO_ARG_RE.match(text.strip())
    if not m:
        raise TargetError(f"invalid repository {text!r}: use owner/repo")
    return Target(m.group(1), m.group(2))


def parse_remote_url(url: str) -> Target:
    m = _REMOTE_RE.match(url.strip())
    if not m:
        raise TargetError(f"remote URL is not a GitHub repository: {url}")
    return Target(m.group(1), m.group(2))


def _git(*args: str, cwd: str | None = None) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def push_remote(cwd: str | None = None, remote: str | None = None) -> str:
    """Git's effective push remote: `branch.<b>.pushRemote` > `remote.pushDefault` > `origin`."""
    if remote:
        return remote
    branch = _git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=cwd)
    if branch:
        configured = _git("config", "--get", f"branch.{branch}.pushRemote", cwd=cwd)
        if configured:
            return configured
    return _git("config", "--get", "remote.pushDefault", cwd=cwd) or "origin"


def current_target(repo: str | None = None, remote: str | None = None, cwd: str | None = None) -> Target:
    """The repository an operation targets: `--repo`, else the (push) remote's GitHub URL."""
    if repo:
        return parse_repo_arg(repo)
    name = push_remote(cwd, remote)
    url = _git("remote", "get-url", "--push", name, cwd=cwd)
    if not url:
        raise TargetError(f"no git remote {name!r} here; pass --repo owner/repo")
    return parse_remote_url(url)


def resolve(config: Config, target: Target) -> Agent:
    """The most specific scope wins; ties and misses are errors, never a fallback."""
    best = 0
    matches: list[Agent] = []
    for agent in config.agents:
        score = max((s.matches(target.owner, target.repo) for s in agent.scopes), default=0)
        if score > best:
            best, matches = score, [agent]
        elif score and score == best:
            matches.append(agent)
    if not matches:
        raise ResolveError(
            f"no agent identity is allowed to work on {target}; "
            f"a human adds one with `countersign identity scope add <agent> {target}`"
        )
    if len(matches) > 1:
        names = ", ".join(a.name for a in matches)
        raise ResolveError(f"ambiguous: agent identities {names} all claim {target}; narrow their scopes")
    return matches[0]
