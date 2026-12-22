"""User configuration: `~/.config/countersign/config.toml` (design 0002).

The file holds identities and scopes, never secrets. Secrets live under the credentials root
(`~/.config/countersign/credentials/<agent>/private-key.pem`), which the guard blocks for agents.

    version = 1

    [human]
    github_login = "alice"
    name = "Alice Example"
    email = "1000002+alice@users.noreply.github.com"
    signing_key = "~/.ssh/id_ed25519_signing.pub"

    [[agent]]
    name = "personal"            # local handle and credentials directory name
    app_owner = "alice"          # account that owns the App
    app_id = 1000003
    app_slug = "alice-agent"
    bot_user_id = 1000004
    scopes = ["alice/*"]
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA_VERSION = 1

# GitHub logins: alphanumerics and single hyphens. Repository names also allow `.` and `_`.
_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_REPO = r"[A-Za-z0-9._-]{1,100}"
OWNER_RE = re.compile(rf"^{_OWNER}$")
SCOPE_RE = re.compile(rf"^({_OWNER})/(\*|{_REPO})$")
AGENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
APP_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,99}$")


class ConfigError(Exception):
    """The configuration is missing, unreadable or invalid."""


@dataclass(frozen=True)
class Paths:
    config_dir: Path
    cache_dir: Path
    state_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def credentials_dir(self) -> Path:
        return self.config_dir / "credentials"

    @property
    def token_cache_dir(self) -> Path:
        return self.cache_dir / "tokens"

    def private_key(self, agent: str) -> Path:
        return self.credentials_dir / agent / "private-key.pem"


def default_paths(env: dict[str, str] | None = None) -> Paths:
    """XDG locations. The guard's fixed roots assume the defaults (design 0002)."""
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or os.path.expanduser("~"))
    xdg = {
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_STATE_HOME": home / ".local" / "state",
    }
    for key in xdg:
        if env.get(key):
            xdg[key] = Path(env[key])
    return Paths(
        config_dir=xdg["XDG_CONFIG_HOME"] / "countersign",
        cache_dir=xdg["XDG_CACHE_HOME"] / "countersign",
        state_dir=xdg["XDG_STATE_HOME"] / "countersign",
    )


@dataclass(frozen=True)
class Scope:
    owner: str
    repo: str | None  # None means `owner/*`

    @classmethod
    def parse(cls, text: str) -> Scope:
        m = SCOPE_RE.match(text)
        if not m:
            raise ConfigError(f"invalid scope {text!r}: use 'owner/*' or 'owner/repo'")
        return cls(m.group(1), None if m.group(2) == "*" else m.group(2))

    def matches(self, owner: str, repo: str) -> int:
        """0 when it doesn't match; 1 for `owner/*`; 2 for an exact `owner/repo`."""
        if self.owner.lower() != owner.lower():
            return 0
        if self.repo is None:
            return 1
        return 2 if self.repo.lower() == repo.lower() else 0

    def __str__(self) -> str:
        return f"{self.owner}/{self.repo or '*'}"


@dataclass(frozen=True)
class Agent:
    name: str
    app_owner: str
    app_id: int
    app_slug: str
    bot_user_id: int
    scopes: tuple[Scope, ...]

    @property
    def bot_login(self) -> str:
        return f"{self.app_slug}[bot]"

    @property
    def git_name(self) -> str:
        return self.bot_login

    @property
    def git_email(self) -> str:
        return f"{self.bot_user_id}+{self.app_slug}[bot]@users.noreply.github.com"


@dataclass(frozen=True)
class Human:
    github_login: str
    name: str
    email: str
    signing_key: str


@dataclass(frozen=True)
class Config:
    version: int = SCHEMA_VERSION
    human: Human | None = None
    agents: tuple[Agent, ...] = field(default=())

    def agent(self, name: str) -> Agent:
        for a in self.agents:
            if a.name == name:
                return a
        raise ConfigError(f"no agent identity named {name!r}")


def _str(table: dict, key: str, where: str) -> str:
    val = table.get(key)
    if not isinstance(val, str) or not val:
        raise ConfigError(f"{where}: '{key}' must be a non-empty string")
    return val


def _int(table: dict, key: str, where: str) -> int:
    val = table.get(key)
    if not isinstance(val, int) or isinstance(val, bool) or val < 0:
        raise ConfigError(f"{where}: '{key}' must be a non-negative integer")
    return val


def parse_config(data: dict) -> Config:
    version = data.get("version")
    if version != SCHEMA_VERSION:
        raise ConfigError(f"unsupported config version {version!r} (expected {SCHEMA_VERSION})")

    human = None
    if "human" in data:
        h = data["human"]
        if not isinstance(h, dict):
            raise ConfigError("[human] must be a table")
        human = Human(
            github_login=_str(h, "github_login", "[human]"),
            name=_str(h, "name", "[human]"),
            email=_str(h, "email", "[human]"),
            signing_key=_str(h, "signing_key", "[human]"),
        )

    raw_agents = data.get("agent", [])
    if not isinstance(raw_agents, list):
        raise ConfigError("[[agent]] entries must be an array of tables")
    agents: list[Agent] = []
    seen: set[str] = set()
    for i, a in enumerate(raw_agents):
        if not isinstance(a, dict):
            raise ConfigError(f"[[agent]] #{i + 1} must be a table")
        where = f"[[agent]] #{i + 1}"
        name = _str(a, "name", where)
        where = f"agent {name!r}"
        if not AGENT_NAME_RE.match(name):
            raise ConfigError(f"{where}: name must be lowercase letters, digits, '-' or '_'")
        if name in seen:
            raise ConfigError(f"{where}: duplicate agent name")
        seen.add(name)
        owner = _str(a, "app_owner", where)
        if not OWNER_RE.match(owner):
            raise ConfigError(f"{where}: invalid app_owner {owner!r}")
        slug = _str(a, "app_slug", where)
        if not APP_SLUG_RE.match(slug):
            raise ConfigError(f"{where}: invalid app_slug {slug!r}")
        raw_scopes = a.get("scopes", [])
        if not isinstance(raw_scopes, list) or not all(isinstance(s, str) for s in raw_scopes):
            raise ConfigError(f"{where}: scopes must be a list of strings")
        scopes = tuple(Scope.parse(s) for s in raw_scopes)
        for s in scopes:
            # A private App installs only on the account that owns it (design 0002).
            if s.owner.lower() != owner.lower():
                raise ConfigError(f"{where}: scope {s} is outside app_owner {owner!r}")
        agents.append(
            Agent(
                name=name,
                app_owner=owner,
                app_id=_int(a, "app_id", where),
                app_slug=slug,
                bot_user_id=_int(a, "bot_user_id", where),
                scopes=scopes,
            )
        )
    return Config(version=version, human=human, agents=tuple(agents))


def _toml_str(value: str) -> str:
    # JSON string escapes (with non-ASCII as \uXXXX) are valid TOML basic strings.
    return json.dumps(value, ensure_ascii=True)


def dump_config(cfg: Config) -> str:
    lines = ["# countersign configuration (design 0002). No secrets; written by countersign.", f"version = {cfg.version}"]
    if cfg.human:
        h = cfg.human
        lines += ["", "[human]", f"github_login = {_toml_str(h.github_login)}", f"name = {_toml_str(h.name)}",
                  f"email = {_toml_str(h.email)}", f"signing_key = {_toml_str(h.signing_key)}"]
    for a in cfg.agents:
        scopes = ", ".join(_toml_str(str(s)) for s in a.scopes)
        lines += ["", "[[agent]]", f"name = {_toml_str(a.name)}", f"app_owner = {_toml_str(a.app_owner)}",
                  f"app_id = {a.app_id}", f"app_slug = {_toml_str(a.app_slug)}", f"bot_user_id = {a.bot_user_id}",
                  f"scopes = [{scopes}]"]
    return "\n".join(lines) + "\n"


def write_private(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Atomically replace `path`: an exclusive temporary file created with `mode` in the same
    directory (created 0700 when missing), then rename. Never written under the default umask."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def save_config(cfg: Config, paths: Paths | None = None) -> None:
    paths = paths or default_paths()
    text = dump_config(cfg)
    parse_config(tomllib.loads(text))  # never write a file load_config would reject
    write_private(paths.config_file, text.encode())


def load_config(paths: Paths | None = None) -> Config:
    paths = paths or default_paths()
    try:
        raw = paths.config_file.read_bytes()
    except FileNotFoundError:
        raise ConfigError(
            f"no countersign configuration at {paths.config_file}; "
            "a human sets it up with `countersign identity import` or `countersign init`"
        ) from None
    except OSError as exc:
        raise ConfigError(f"cannot read {paths.config_file}: {exc.strerror}") from None
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{paths.config_file}: {exc}") from None
    return parse_config(data)
