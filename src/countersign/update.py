"""`countersign update`, `status` and `eject` (design 0003).

update: bring a repository's managed content to the installed tool's version.
- The target is always the installed tool's templates (`--from-source`: this checkout's
  `src/countersign/templates/`, countersign's own repository only, human-only).
- Drift is judged against `.countersign.lock`: content countersign wrote and nobody changed is
  replaced; modified content is reported and kept (unless `--force`); content no longer shipped is
  removed when unmodified.
- Requires a clean working tree, so an interrupted update is undone with `git checkout -- . &&
  git clean -fd`. It never commits: the human (signed commit) or agent (`git agent commit`) does.

status: tool and pinned versions, drift, and whether the git hooks are active.
eject: record a managed path as the project's own (`ejected` in .countersign.toml); human-only,
because it changes the protected policy file.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from countersign import __version__
from countersign import templating as t
from countersign.project import POLICY_FILE, ProjectConfig, ProjectConfigError, load_project

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[.-]?(dev|a|b|rc)(\d*))?$")
_PRE_ORDER = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4}


class UpdateError(Exception):
    """The update cannot run as requested (exit code 1)."""


class DriftError(Exception):
    """Managed content was modified locally and was not replaced (exit code 3)."""


def version_key(v: str) -> tuple:
    m = _VERSION_RE.match(v)
    if not m:
        raise UpdateError(f"unrecognized version {v!r}")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), _PRE_ORDER[m.group(4)], int(m.group(5) or 0))


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def load_lock(root: Path) -> tuple[str, dict]:
    text = _read(root / t.LOCK_FILE)
    if text is None:
        raise UpdateError(f"no {t.LOCK_FILE}; run `countersign adopt` first")
    return t.parse_lock(text)


@dataclass(frozen=True)
class Change:
    path: str
    block: str | None
    status: str  # "unchanged" | "update" | "create" | "modified" | "remove" | "modified-removed"
    new_text: str | None = None  # file content to write; None with "remove" means delete the file
    owned: str | None = None  # what countersign owns afterwards (for the lock)
    entry: t.Entry | None = None


def plan_update(root: Path, project: ProjectConfig, lock: dict, force: bool = False) -> list[Change]:
    changes: list[Change] = []
    seen: set[tuple[str, str | None]] = set()
    for e in t.selected(project):
        key = (e.path, e.block)
        seen.add(key)
        if e.kind == t.SEEDED:
            continue
        existing = _read(root / e.path)
        rendered = t.render(e, project)
        current = t.owned(existing, e)
        if current == rendered:
            changes.append(Change(e.path, e.block, "unchanged", None, rendered, e))
            continue
        row = lock.get(key)
        modified = current is not None and (row is None or t.sha256(current) != row.sha256)
        if modified and not force:
            changes.append(Change(e.path, e.block, "modified", None, current, e))
            continue
        if e.kind == t.MANAGED:
            new_text = rendered
        elif e.kind == t.BLOCK:
            new_text = t.apply_block(existing, e, rendered, project)
        else:
            new_text = t.apply_entries(existing, e, rendered)
        changes.append(Change(e.path, e.block, "create" if current is None else "update", new_text, rendered, e))

    # Content countersign installed before but no longer ships (or that the project ejected).
    for key, row in sorted(lock.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        if key in seen:
            continue
        path, block = key
        if path in project.ejected:
            continue  # the project owns it now: dropped from the lock, left as it is
        existing = _read(root / path)
        if existing is None:
            continue
        if row.kind == t.MANAGED:
            current = existing
        elif row.kind == t.BLOCK:
            current = t.extract_block(existing, path, block)
        else:
            current = None  # hook entries of a removed harness module: left for the human
        if current is None or (t.sha256(current) != row.sha256 and not force):
            changes.append(Change(path, block, "modified-removed"))
            continue
        if row.kind == t.MANAGED:
            changes.append(Change(path, None, "remove"))
        else:
            lines = existing.splitlines(keepends=True)
            begin = next(i for i, ln in enumerate(lines) if f"countersign:begin {block}" in ln)
            end = next(i for i, ln in enumerate(lines) if f"countersign:end {block}" in ln)
            changes.append(Change(path, block, "remove", "".join(lines[:begin] + lines[end + 1:])))
    return changes


def write_lock_rows(version: str, rows: list[t.LockEntry]) -> str:
    import json

    files = sorted(
        ({"path": r.path, "kind": r.kind, **({"block": r.block} if r.block else {}), "sha256": r.sha256} for r in rows),
        key=lambda r: (r["path"], r.get("block") or ""),
    )
    return json.dumps({"lock_version": t.LOCK_VERSION, "countersign": version, "files": files}, indent=2) + "\n"


def lock_after(version: str, changes: list[Change], lock: dict) -> str:
    """New hashes for content countersign now owns as rendered; the *old* rows for anything left
    modified, so it stays flagged until a human resolves it; nothing for removed content."""
    rows: list[t.LockEntry] = []
    for c in changes:
        if c.status in ("unchanged", "update", "create") and c.entry is not None and c.owned is not None:
            rows.append(t.LockEntry(c.path, c.entry.kind, t.sha256(c.owned), c.block))
        elif c.status in ("modified", "modified-removed") and (c.path, c.block) in lock:
            rows.append(lock[(c.path, c.block)])
    return write_lock_rows(version, rows)


def set_version(policy_text: str, version: str) -> str:
    new, n = re.subn(r'^countersign\s*=\s*"[^"\n]*"', f'countersign = "{version}"', policy_text, count=1, flags=re.M)
    if n != 1:
        raise UpdateError(f"{POLICY_FILE} has no top-level `countersign = \"...\"` line to update")
    return new


def set_ejected(policy_text: str, ejected: tuple[str, ...]) -> str:
    value = "[" + ", ".join(f'"{p}"' for p in ejected) + "]"
    new, n = re.subn(r"^ejected\s*=\s*\[[^\]\n]*\]", f"ejected = {value}", policy_text, count=1, flags=re.M)
    if n != 1:
        raise UpdateError(f"{POLICY_FILE} has no single-line `ejected = [...]` to update")
    return new


def _clean(root: Path) -> bool:
    res = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=False)
    return res.returncode == 0 and not res.stdout.strip()


@dataclass(frozen=True)
class UpdateResult:
    changes: tuple[Change, ...]
    written: tuple[str, ...]
    old_version: str
    new_version: str

    @property
    def modified(self) -> list[Change]:
        return [c for c in self.changes if c.status in ("modified", "modified-removed")]


def run_update(root: Path, force: bool = False, version: str = __version__, require_clean: bool = True) -> UpdateResult:
    try:
        project = load_project(root)
    except ProjectConfigError as exc:
        raise UpdateError(str(exc)) from None
    pinned, lock = load_lock(root)
    if version_key(project.countersign) > version_key(version):
        raise UpdateError(f"this repository is pinned to countersign {project.countersign}; the installed tool is "
                          f"{version}. Install countersign >= {project.countersign}.")
    if require_clean and not _clean(root):
        raise UpdateError("the working tree is not clean; commit or stash first, so the update is easy to review "
                          "and to undo")
    project = replace(project, countersign=version)
    changes = plan_update(root, project, lock, force)
    written: list[str] = []
    for c in changes:
        path = root / c.path
        if c.status in ("create", "update"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(c.new_text or "", encoding="utf-8")
            if c.entry and c.entry.executable:
                os.chmod(path, 0o755)
            written.append(c.path)
        elif c.status == "remove":
            if c.new_text is None:
                path.unlink()
            else:
                path.write_text(c.new_text, encoding="utf-8")
            written.append(c.path)
    lock_text = lock_after(version, changes, lock)
    if _read(root / t.LOCK_FILE) != lock_text:
        (root / t.LOCK_FILE).write_text(lock_text, encoding="utf-8")
        written.append(t.LOCK_FILE)
    policy_path = root / POLICY_FILE
    policy_text = policy_path.read_text(encoding="utf-8")
    new_policy = set_version(policy_text, version)
    if new_policy != policy_text:
        policy_path.write_text(new_policy, encoding="utf-8")
        written.append(POLICY_FILE)
    return UpdateResult(tuple(changes), tuple(written), pinned, version)


@dataclass(frozen=True)
class Status:
    tool_version: str
    pinned_version: str
    drift: tuple[Change, ...]
    pending: tuple[Change, ...]
    hooks_active: bool


def status(root: Path) -> Status:
    try:
        project = load_project(root)
    except ProjectConfigError as exc:
        raise UpdateError(str(exc)) from None
    _, lock = load_lock(root)
    changes = plan_update(root, replace(project, countersign=__version__), lock)
    hooks = subprocess.run(["git", "config", "core.hooksPath"], cwd=root, capture_output=True, text=True, check=False)
    return Status(
        __version__, project.countersign,
        tuple(c for c in changes if c.status in ("modified", "modified-removed")),
        tuple(c for c in changes if c.status in ("create", "update", "remove")),
        hooks.stdout.strip() == ".githooks",
    )


def eject(root: Path, path: str) -> ProjectConfig:
    project = load_project(root)
    rel = os.path.normpath(path)
    if rel.startswith("..") or os.path.isabs(rel):
        raise UpdateError(f"{path} is not inside the repository")
    if not any(e.path == rel for e in t.selected(project)):
        raise UpdateError(f"{rel} is not a countersign-managed path in this repository")
    if rel in project.ejected:
        return project
    policy_path = root / POLICY_FILE
    policy_path.write_text(set_ejected(policy_path.read_text(encoding="utf-8"), (*project.ejected, rel)),
                           encoding="utf-8")
    version, lock = load_lock(root)
    # Only the ejected path leaves the lock; every other row keeps its hash, so no other local
    # modification is blessed by the eject.
    rows = [r for (p, _), r in lock.items() if p != rel]
    (root / t.LOCK_FILE).write_text(write_lock_rows(version, rows), encoding="utf-8")
    return load_project(root)
