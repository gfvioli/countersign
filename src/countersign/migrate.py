"""`countersign identity import`: migrate the pre-countersign setup (design 0002, "Migration").

The legacy setup has, per GitHub owner, git settings `agent.<owner>.name|email|appdir` and an App
directory holding `app-id` and `private-key.pem`, plus a `~/.local/bin/gh-app-token` helper.
Import (human-only):
1. establishes the human identity: the first-run bootstrap of `identity add human` when no trust
   anchor exists yet (design 0005), otherwise a presence proof;
2. for each legacy owner: derives the App slug and bot user ID from the git settings, reads the App
   ID, checks that the key authenticates as that App (`GET /app`), then moves the key into the
   credentials root without printing it;
3. writes the `[[agent]]` entries (scope `<owner>/*`; narrow with `identity scope`);
4. replaces `~/.local/bin/gh-app-token` with a shim that calls `countersign token`, keeping the old
   script as `gh-app-token.legacy`.

The legacy git settings stay in place: the guard keeps protecting `agent.<owner>.appdir`, and
`git agent` ignores them once a countersign config exists.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from countersign import config as cs_config
from countersign import github as cs_github

_EMAIL_RE = re.compile(r"^(\d+)\+([a-z0-9][a-z0-9-]*)\[bot\]@users\.noreply\.github\.com$")
SHIM = """#!/bin/sh
# gh-app-token shim (countersign identity import): installation tokens now come from countersign.
# The previous helper is kept next to this file as gh-app-token.legacy.
if [ "$#" -gt 0 ]; then exec countersign token --repo "$1"; fi
exec countersign token
"""


class ImportError_(Exception):
    """The legacy setup cannot be imported as it is (exit code 1)."""


@dataclass(frozen=True)
class LegacyAgent:
    owner: str
    git_name: str
    git_email: str
    appdir: Path

    @property
    def slug(self) -> str:
        return self.git_name.removesuffix("[bot]")


def legacy_agents(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> list[LegacyAgent]:
    """Owners with a complete `agent.<owner>.name|email|appdir` set in the global git config
    (includes followed: the legacy setup lives in an included file)."""
    res = run(["git", "config", "--global", "--includes", "--get-regexp", r"^agent\."],
              capture_output=True, text=True, check=False)
    values: dict[str, dict[str, str]] = {}
    for line in res.stdout.splitlines():
        key, _, value = line.partition(" ")
        parts = key.split(".")
        if len(parts) == 3:
            values.setdefault(parts[1], {})[parts[2]] = value.strip()
    found = []
    for owner, v in sorted(values.items()):
        if {"name", "email", "appdir"} <= v.keys():
            found.append(LegacyAgent(owner, v["name"], v["email"], Path(os.path.expanduser(v["appdir"]))))
    return found


def agent_name(owner: str) -> str:
    name = re.sub(r"[^a-z0-9_-]", "-", owner.lower()).strip("-") or "agent"
    return name[:63]


def plan(legacy: LegacyAgent, cfg: cs_config.Config) -> cs_config.Agent:
    m = _EMAIL_RE.match(legacy.git_email)
    if not m or m.group(2) != legacy.slug:
        raise ImportError_(f"agent.{legacy.owner}.email {legacy.git_email!r} does not match "
                           f"agent.{legacy.owner}.name {legacy.git_name!r}")
    try:
        app_id = int((legacy.appdir / "app-id").read_text().strip())
    except (OSError, ValueError):
        raise ImportError_(f"no readable app-id in {legacy.appdir}") from None
    if not (legacy.appdir / "private-key.pem").is_file():
        raise ImportError_(f"no private-key.pem in {legacy.appdir}")
    return cs_config.Agent(agent_name(legacy.owner), legacy.owner, app_id, legacy.slug, int(m.group(1)),
                           (cs_config.Scope(legacy.owner, None),))


def verify_key(agent: cs_config.Agent, key: Path, api: cs_github.GitHubApi) -> None:
    jwt = cs_github.app_jwt(agent, key)
    resp = api.request("GET", "/app", jwt)
    data = resp.data if isinstance(resp.data, dict) else {}
    if resp.status != 200 or data.get("id") != agent.app_id or data.get("slug") != agent.app_slug:
        raise ImportError_(f"the key in {key.parent} does not authenticate as {agent.app_slug} "
                           f"(App ID {agent.app_id}): HTTP {resp.status}")


@dataclass(frozen=True)
class ImportResult:
    imported: tuple[str, ...]
    skipped: tuple[str, ...]
    shim: Path | None


def import_agents(
    paths: cs_config.Paths,
    api: cs_github.GitHubApi | None = None,
    bin_dir: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    say: Callable[[str], object] = print,
) -> ImportResult:
    api = api or cs_github.GitHubApi()
    cfg = cs_config.load_config(paths)
    legacy = legacy_agents(run)
    if not legacy:
        raise ImportError_("no legacy agent.<owner>.name/email/appdir git settings found")
    imported, skipped = [], []
    for item in legacy:
        if any(a.app_slug == item.slug for a in cfg.agents):
            skipped.append(f"{item.owner} ({item.slug} already configured)")
            continue
        agent = plan(item, cfg)
        if any(a.name == agent.name for a in cfg.agents):
            raise ImportError_(f"an agent named {agent.name!r} already exists; rename it first")
        source = item.appdir / "private-key.pem"
        verify_key(agent, source, api)
        cs_config.write_private(paths.private_key(agent.name), source.read_bytes())
        cfg = replace(cfg, agents=(*cfg.agents, agent))
        cs_config.save_config(cfg, paths)  # saved per agent: a later failure keeps earlier imports
        source.unlink()
        imported.append(f"{item.owner} -> {agent.name} ({agent.git_name})")
        say(f"imported {item.owner}: agent {agent.name!r}, {agent.git_name}, scope {item.owner}/*")
    shim = install_shim(bin_dir or Path.home() / ".local" / "bin")
    return ImportResult(tuple(imported), tuple(skipped), shim)


def install_shim(bin_dir: Path) -> Path | None:
    helper = bin_dir / "gh-app-token"
    if not helper.exists() and not helper.is_symlink():
        return None
    if helper.is_file() and helper.read_text(errors="replace") == SHIM:
        return helper
    legacy = bin_dir / "gh-app-token.legacy"
    if not legacy.exists():
        os.replace(helper, legacy)
    else:
        helper.unlink()
    fd = os.open(helper, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755)
    with os.fdopen(fd, "w") as fh:
        fh.write(SHIM)
    return helper
