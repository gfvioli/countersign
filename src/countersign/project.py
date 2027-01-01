"""`.countersign.toml`: a repository's countersign policy (design 0003). Committed and reviewed;
agents cannot write it (guard R11), and CI evaluates it from the base branch (#19).

    countersign = "0.1.0"
    modules = ["core", "adr", "ci", "harness:claude", "harness:pi", "harness:antigravity"]
    ejected = []

    [project]
    name = "widgets"
    default_branch = "main"
    maintainers = ["alice"]

    [agents]
    accepted_bots = ["alice-agent[bot]"]

    [guard]
    engine = "vendored"
    extra_engines = []
    extra_protected_paths = []
    locked_paths = []

    [protect]
    required_checks = []
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from countersign.config import OWNER_RE

POLICY_FILE = ".countersign.toml"
MODULES = ("core", "adr", "ci", "harness:claude", "harness:pi", "harness:antigravity")
DEFAULT_MODULES = MODULES
ENGINES = ("vendored", "installed")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[.-]?(?:dev|a|b|rc)\d*)?$")
_BOT_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\[bot\]$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")


class ProjectConfigError(Exception):
    """`.countersign.toml` is missing or invalid."""


def _repo_path(value: str, where: str) -> str:
    p = value.strip()
    if not p or p.startswith(("/", "~")) or ".." in Path(p).parts:
        raise ProjectConfigError(f"{where}: {value!r} must be a path inside the repository")
    return p


@dataclass(frozen=True)
class ProjectConfig:
    countersign: str
    name: str
    maintainers: tuple[str, ...]
    default_branch: str = "main"
    modules: tuple[str, ...] = DEFAULT_MODULES
    ejected: tuple[str, ...] = ()
    accepted_bots: tuple[str, ...] = ()
    engine: str = "vendored"
    extra_engines: tuple[str, ...] = ()
    extra_protected_paths: tuple[str, ...] = ()
    locked_paths: tuple[str, ...] = ()
    required_checks: tuple[str, ...] = field(default=())

    def variables(self) -> dict[str, str]:
        """Values templates may use as `@@{name}`."""
        return {
            "project_name": self.name,
            "default_branch": self.default_branch,
            "maintainers_csv": ",".join(self.maintainers),
            "codeowners": " ".join(f"@{m}" for m in self.maintainers),
            "countersign_url": "https://github.com/gfvioli/countersign",
            "countersign_version": self.countersign,
        }


def _strings(table: dict, key: str, where: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ProjectConfigError(f"{where}.{key} must be a list of strings")
    return tuple(value)


def _table(data: dict, key: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ProjectConfigError(f"[{key}] must be a table")
    return value


def parse_project(data: dict) -> ProjectConfig:
    version = data.get("countersign")
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise ProjectConfigError(f"countersign = {version!r} must be a version like \"0.1.0\"")
    modules = _strings(data, "modules", "") if "modules" in data else DEFAULT_MODULES
    unknown = [m for m in modules if m not in MODULES]
    if unknown:
        raise ProjectConfigError(
            f"unknown modules {unknown}; known: {', '.join(MODULES)}. If they are spelled correctly, this countersign "
            "is older than the repository's policy: a human runs `uv tool install --reinstall "
            "git+https://github.com/gfvioli/countersign`")
    if "core" not in modules:
        raise ProjectConfigError("the 'core' module cannot be removed")
    ejected = tuple(_repo_path(p, "ejected") for p in _strings(data, "ejected", ""))

    project = _table(data, "project")
    name = project.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProjectConfigError("[project] name must be a non-empty string")
    branch = project.get("default_branch", "main")
    if not isinstance(branch, str) or not _BRANCH_RE.match(branch):
        raise ProjectConfigError(f"[project] default_branch {branch!r} is not a branch name")
    maintainers = _strings(project, "maintainers", "[project]")
    if not maintainers:
        raise ProjectConfigError("[project] maintainers needs at least one human GitHub login")
    for m in maintainers:
        if not OWNER_RE.match(m) or m.endswith("[bot]"):
            raise ProjectConfigError(f"[project] maintainers: {m!r} is not a human GitHub login")

    bots = _strings(_table(data, "agents"), "accepted_bots", "[agents]")
    for b in bots:
        if not _BOT_RE.match(b):
            raise ProjectConfigError(f"[agents] accepted_bots: {b!r} is not an App bot login (<slug>[bot])")

    guard = _table(data, "guard")
    engine = guard.get("engine", "vendored")
    if engine not in ENGINES:
        raise ProjectConfigError(f"[guard] engine must be one of {', '.join(ENGINES)}")
    protect = _table(data, "protect")
    return ProjectConfig(
        countersign=version,
        name=name.strip(),
        maintainers=maintainers,
        default_branch=branch,
        modules=tuple(modules),
        ejected=ejected,
        accepted_bots=bots,
        engine=engine,
        extra_engines=tuple(_repo_path(p, "[guard] extra_engines") for p in _strings(guard, "extra_engines", "[guard]")),
        extra_protected_paths=_strings(guard, "extra_protected_paths", "[guard]"),
        locked_paths=tuple(_repo_path(p, "[guard] locked_paths") for p in _strings(guard, "locked_paths", "[guard]")),
        required_checks=_strings(protect, "required_checks", "[protect]"),
    )


def load_project(repo_root: Path) -> ProjectConfig:
    path = repo_root / POLICY_FILE
    try:
        return parse_project(tomllib.loads(path.read_text()))
    except FileNotFoundError:
        raise ProjectConfigError(f"no {POLICY_FILE} in {repo_root}; set it up with `countersign adopt`") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ProjectConfigError(f"{path}: {exc}") from None


def _arr(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(json.dumps(v) for v in values) + "]"


def dump_project(p: ProjectConfig) -> str:
    text = f"""# countersign policy for this repository (design 0003). Reviewed like code; agents can't edit it.
countersign = {json.dumps(p.countersign)}
modules = {_arr(p.modules)}
ejected = {_arr(p.ejected)}

[project]
name = {json.dumps(p.name)}
default_branch = {json.dumps(p.default_branch)}
maintainers = {_arr(p.maintainers)}

[agents]
accepted_bots = {_arr(p.accepted_bots)}

[guard]
engine = {json.dumps(p.engine)}
extra_engines = {_arr(p.extra_engines)}
extra_protected_paths = {_arr(p.extra_protected_paths)}
locked_paths = {_arr(p.locked_paths)}

[protect]
required_checks = {_arr(p.required_checks)}
"""
    assert parse_project(tomllib.loads(text)) == p  # never write a file that would not load back
    return text
