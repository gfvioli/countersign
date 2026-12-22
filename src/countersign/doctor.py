"""`countersign doctor` (identity part, design 0002 "doctor checks"): every check is a line with a
status and, when it isn't ok, the one command that fixes it. Read-only; never human-only."""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from countersign import config as cs_config
from countersign import github as cs_github
from countersign import identity as cs_identity
from countersign import presence

OK, WARN, FAIL = "ok", "warn", "FAIL"


@dataclass(frozen=True)
class Check:
    status: str
    name: str
    detail: str = ""
    fix: str = ""


def _mode(path) -> int | None:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def tool_checks(which: Callable[[str], str | None] = shutil.which) -> list[Check]:
    out = [Check(OK if sys.version_info >= (3, 11) else FAIL, "python", sys.version.split()[0],
                 "" if sys.version_info >= (3, 11) else "install Python 3.11+")]
    for tool, why in (("git", "commits"), ("openssl", "App JWT signing"), ("ssh-keygen", "presence proofs"),
                      ("gh", "human-only GitHub setup")):
        out.append(Check(OK, tool, why) if which(tool) else
                     Check(FAIL if tool != "gh" else WARN, tool, f"not found ({why})", f"install {tool}"))
    py3 = which("python3")
    if py3:
        res = subprocess.run([py3, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                             capture_output=True, text=True, check=False)
        ver = res.stdout.strip()
        ok = res.returncode == 0 and tuple(int(x) for x in ver.split(".")) >= (3, 9)
        out.append(Check(OK if ok else FAIL, "python3 on PATH", f"{ver} (vendored guards need 3.9+)",
                         "" if ok else "put Python 3.9+ first on PATH for harness hooks"))
    return out


def human_checks(paths: cs_config.Paths, cfg: cs_config.Config, api: cs_github.GitHubApi,
                 git_config: Callable[[str], str]) -> list[Check]:
    fix = "countersign identity add human"
    h = cfg.human
    if h is None:
        return [Check(FAIL, "human identity", "no [human] in config.toml", fix)]
    out: list[Check] = []
    key = presence.private_key_path(h.signing_key)
    try:
        presence.refuse_empty_passphrase(key)
        out.append(Check(OK, "signing key", f"{key} is passphrase-protected"))
    except (presence.PresenceError, presence.PresenceSetupError) as exc:
        out.append(Check(FAIL, "signing key", str(exc), fix))
    anchor = presence.trust_anchor(paths)
    try:
        material = " ".join(Path(f"{key}.pub").read_text().split()[:2])
    except OSError:
        material = ""
    try:
        trusted = material and material in anchor.read_text()
        out.append(Check(OK if trusted else FAIL, "trust anchor",
                         "holds the configured key" if trusted else "does not hold the configured key",
                         "" if trusted else f"{fix} --rotate"))
    except OSError:
        out.append(Check(FAIL, "trust anchor", f"missing: {anchor}", fix))
    if _mode(anchor) not in (None, 0o600):
        out.append(Check(FAIL, "trust anchor mode", oct(_mode(anchor) or 0), f"chmod 600 {anchor}"))
    resp = api.request("GET", f"/users/{h.github_login}/ssh_signing_keys", None)
    if resp.status == 200 and isinstance(resp.data, list):
        listed = material and any(material in str(k.get("key", "")) for k in resp.data)
        out.append(Check(OK if listed else FAIL, "GitHub signing key",
                         f"registered for {h.github_login}" if listed else f"not registered for {h.github_login}",
                         "" if listed else fix))
    else:
        out.append(Check(WARN, "GitHub signing key", f"could not check (HTTP {resp.status})"))
    gpgsign = git_config("commit.gpgsign")
    out.append(Check(OK if gpgsign == "true" else FAIL, "commit.gpgsign", gpgsign or "unset",
                     "" if gpgsign == "true" else fix))
    return out


def agent_checks(paths: cs_config.Paths, agent: cs_config.Agent, api: cs_github.GitHubApi) -> list[Check]:
    name = f"agent {agent.name}"
    fix_key = f"countersign identity rotate-key {agent.name}"
    out: list[Check] = []
    key = paths.private_key(agent.name)
    if not key.is_file():
        return [Check(FAIL, name, f"private key missing: {key}", fix_key)]
    modes_ok = _mode(key) == 0o600 and _mode(key.parent) == 0o700
    out.append(Check(OK if modes_ok else FAIL, f"{name} key files", "0600 key in a 0700 directory" if modes_ok else
                     f"key {oct(_mode(key) or 0)}, dir {oct(_mode(key.parent) or 0)}",
                     "" if modes_ok else f"chmod 700 {key.parent} && chmod 600 {key}"))
    try:
        resp = api.request("GET", "/app", cs_github.app_jwt(agent, key))
    except cs_github.GitHubError as exc:
        return [*out, Check(FAIL, f"{name} App JWT", str(exc), fix_key)]
    data = resp.data if isinstance(resp.data, dict) else {}
    if resp.status != 200:
        out.append(Check(FAIL, f"{name} App JWT", f"HTTP {resp.status} {data.get('message', '')}".strip(), fix_key))
    elif data.get("id") != agent.app_id or data.get("slug") != agent.app_slug:
        out.append(Check(FAIL, f"{name} App", f"key belongs to {data.get('slug')} ({data.get('id')}), config says "
                         f"{agent.app_slug} ({agent.app_id})", f"countersign identity remove {agent.name}"))
    else:
        out.append(Check(OK, f"{name} App", f"{agent.app_slug} (App ID {agent.app_id}) authenticates"))
    resp = api.request("GET", f"/users/{agent.app_slug}%5Bbot%5D", None)
    bot = resp.data.get("id") if resp.status == 200 and isinstance(resp.data, dict) else None
    out.append(Check(OK if bot == agent.bot_user_id else FAIL, f"{name} bot user",
                     f"{agent.git_name} is user {bot}" if bot else f"lookup failed (HTTP {resp.status})",
                     "" if bot == agent.bot_user_id else f"fix bot_user_id in config (GitHub says {bot})"))
    try:
        from countersign.cli import _mismatches

        notes = _mismatches(agent, cs_github.list_installations(paths, agent, api))
        out.append(Check(WARN if notes else OK, f"{name} installations", "; ".join(notes) or "match the scopes",
                         f"countersign identity grant {agent.name} <owner/repo>" if notes else ""))
    except cs_github.GitHubError as exc:
        out.append(Check(WARN, f"{name} installations", str(exc)))
    return out


def repo_checks(paths: cs_config.Paths, cfg: cs_config.Config, api: cs_github.GitHubApi) -> list[Check]:
    try:
        target = cs_identity.current_target()
    except cs_identity.TargetError:
        return [Check(OK, "repository", "not in a GitHub repository; skipped")]
    try:
        agent = cs_identity.resolve(cfg, target)
    except cs_identity.ResolveError as exc:
        return [Check(FAIL, f"repository {target}", str(exc), f"countersign identity scope add <agent> {target}")]
    out = [Check(OK, f"repository {target}", f"git agent commits as {agent.git_name}")]
    try:
        cs_github.get_token(paths, agent, target, api)
        out.append(Check(OK, f"token for {target}", "an installation token can be minted"))
    except cs_github.NotInstalled as exc:
        out.append(Check(FAIL, f"token for {target}", str(exc), f"countersign identity grant {agent.name} {target}"))
    except cs_github.GitHubError as exc:
        out.append(Check(FAIL, f"token for {target}", str(exc)))
    return out


def run_doctor(
    paths: cs_config.Paths | None = None,
    only_agent: str | None = None,
    api: cs_github.GitHubApi | None = None,
    git_config: Callable[[str], str] | None = None,
) -> list[Check]:
    paths = paths or cs_config.default_paths()
    api = api or cs_github.GitHubApi()
    git_config = git_config or (lambda key: subprocess.run(
        ["git", "config", "--get", key], capture_output=True, text=True, check=False).stdout.strip())
    checks = tool_checks()
    try:
        cfg = cs_config.load_config(paths)
    except cs_config.ConfigError as exc:
        return [*checks, Check(FAIL, "config", str(exc), "countersign identity import (or identity add human)")]
    checks.append(Check(OK, "config", str(paths.config_file)))
    agents = [a for a in cfg.agents if only_agent in (None, a.name)]
    if only_agent and not agents:
        return [*checks, Check(FAIL, "agent", f"no agent named {only_agent!r}")]
    if only_agent is None:
        checks += human_checks(paths, cfg, api, git_config)
    for agent in agents:
        checks += agent_checks(paths, agent, api)
    if not cfg.agents:
        checks.append(Check(WARN, "agents", "none configured", "countersign identity add agent <name> --owner <account>"))
    if only_agent is None:
        checks += repo_checks(paths, cfg, api)
    return checks


def as_json(checks: list[Check]) -> list[dict]:
    return [asdict(c) for c in checks]
