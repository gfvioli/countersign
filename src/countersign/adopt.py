"""`countersign adopt`: write countersign's managed content into a repository (design 0003).

1. The policy comes from an existing `.countersign.toml`, or is built from options and defaults:
   project name (the directory), maintainers (the human identity's login), accepted bots (the bot
   of the agent identity whose scope covers the repository), guard engine `vendored`.
2. Every selected manifest entry is planned against the working tree. A file (or block, or hook
   entry) that exists and differs from what countersign would write is a **conflict**, and nothing
   is written until each conflict is resolved: `--adopt-existing` keeps the file and records it as
   ejected; `--overwrite` replaces it; or the human edits it first.
3. Files, `.countersign.toml` and `.countersign.lock` are written; `core.hooksPath` is set.

Content always comes from the installed tool's templates, never from the repository, so running
it (agents included) can only install reviewed countersign content.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from countersign import __version__
from countersign import templating as t
from countersign.project import POLICY_FILE, ProjectConfig, ProjectConfigError, dump_project, load_project


class AdoptError(Exception):
    """The repository cannot be adopted as requested (exit code 1)."""


@dataclass(frozen=True)
class Action:
    entry: t.Entry
    status: str  # "create" | "update" | "unchanged" | "conflict" | "seed" | "keep"
    new_text: str | None  # the full file to write, when anything is written
    owned: str  # what countersign owns after writing (for the lock)
    detail: str = ""


def repo_root(cwd: str | None = None) -> Path:
    res = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise AdoptError("not inside a git repository (run `git init` first)")
    return Path(res.stdout.strip())


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def plan_entry(root: Path, entry: t.Entry, project: ProjectConfig) -> Action:
    path = root / entry.path
    existing = _read(path)
    rendered = t.render(entry, project)
    if entry.kind == t.SEEDED:
        return Action(entry, "keep" if existing is not None else "seed", None if existing is not None else rendered, rendered)
    if entry.kind == t.MANAGED:
        if existing is None:
            return Action(entry, "create", rendered, rendered)
        if existing == rendered:
            return Action(entry, "unchanged", None, rendered)
        return Action(entry, "conflict", rendered, rendered, "exists with different content")
    try:
        current = t.owned(existing, entry)
        if entry.kind == t.BLOCK:
            new_text = t.apply_block(existing, entry, rendered, project)
        else:
            new_text = t.apply_entries(existing, entry, rendered)
    except t.TemplateError as exc:
        return Action(entry, "conflict", None, rendered, str(exc))
    if current is None:
        return Action(entry, "create" if existing is None else "update", new_text, rendered)
    if current == rendered:
        return Action(entry, "unchanged", None, rendered)
    what = f"block {entry.block!r}" if entry.kind == t.BLOCK else "countersign hook entry"
    return Action(entry, "conflict", new_text, rendered, f"{what} differs")


def default_project(root: Path, name: str | None, maintainers: list[str], bots: list[str], engine: str,
                    modules: list[str] | None) -> ProjectConfig:
    from countersign import config as cs_config
    from countersign import identity as cs_identity

    cfg = None
    try:
        cfg = cs_config.load_config()
    except cs_config.ConfigError:
        pass
    if not maintainers and cfg and cfg.human:
        maintainers = [cfg.human.github_login]
    if not bots and cfg:
        try:
            bots = [cs_identity.resolve(cfg, cs_identity.current_target(cwd=str(root))).bot_login]
        except (cs_identity.ResolveError, cs_identity.TargetError):
            bots = []
    if not maintainers:
        raise AdoptError("no maintainer: pass --maintainer <github-login> (or set up `countersign identity add human`)")
    from countersign.project import DEFAULT_MODULES, parse_project

    data = {
        "countersign": __version__,
        "modules": modules or list(DEFAULT_MODULES),
        "project": {"name": name or root.name, "maintainers": maintainers},
        "agents": {"accepted_bots": bots},
        "guard": {"engine": engine},
    }
    try:
        return parse_project(data)
    except ProjectConfigError as exc:
        raise AdoptError(str(exc)) from None


@dataclass(frozen=True)
class Plan:
    root: Path
    project: ProjectConfig
    actions: tuple[Action, ...]
    policy_exists: bool

    @property
    def conflicts(self) -> list[Action]:
        return [a for a in self.actions if a.status == "conflict"]


def plan(root: Path, project: ProjectConfig, policy_exists: bool) -> Plan:
    return Plan(root, project, tuple(plan_entry(root, e, project) for e in t.selected(project)), policy_exists)


def resolve_conflicts(p: Plan, adopt_existing: bool, overwrite: bool) -> Plan:
    """--adopt-existing ejects conflicting paths (the project keeps them); --overwrite writes ours.
    Unwritable conflicts (broken markers, unparseable JSON) can only be fixed by hand."""
    if adopt_existing and overwrite:
        raise AdoptError("--adopt-existing and --overwrite exclude each other")
    if not p.conflicts:
        return p
    hard = [a for a in p.conflicts if a.new_text is None]
    if hard:
        raise AdoptError("fix these by hand first:\n" + "\n".join(f"  {a.entry.path}: {a.detail}" for a in hard))
    if overwrite:
        return replace(p, actions=tuple(replace(a, status="update") if a.status == "conflict" else a for a in p.actions))
    if adopt_existing:
        ejected = tuple(dict.fromkeys((*p.project.ejected, *(a.entry.path for a in p.conflicts))))
        return plan(p.root, replace(p.project, ejected=ejected), p.policy_exists)
    return p


def write(p: Plan) -> list[str]:
    """Apply a conflict-free plan. Returns the paths written."""
    assert not p.conflicts
    written = []
    for a in p.actions:
        if a.new_text is None:
            continue
        path = p.root / a.entry.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(a.new_text, encoding="utf-8")
        if a.entry.executable:
            os.chmod(path, 0o755)
        written.append(a.entry.path)
    if not p.policy_exists:
        (p.root / POLICY_FILE).write_text(dump_project(p.project), encoding="utf-8")
        written.append(POLICY_FILE)
    lock = t.build_lock(p.project.countersign, [(a.entry, a.owned) for a in p.actions])
    lock_path = p.root / t.LOCK_FILE
    if _read(lock_path) != lock:
        lock_path.write_text(lock, encoding="utf-8")
        written.append(t.LOCK_FILE)
    if "core" in p.project.modules:
        subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=p.root, check=True)
    return written


def load_or_default(root: Path, name: str | None, maintainers: list[str], bots: list[str], engine: str,
                    modules: list[str] | None) -> tuple[ProjectConfig, bool]:
    if (root / POLICY_FILE).exists():
        try:
            return load_project(root), True
        except ProjectConfigError as exc:
            raise AdoptError(str(exc)) from None
    return default_project(root, name, maintainers, bots, engine, modules), False
