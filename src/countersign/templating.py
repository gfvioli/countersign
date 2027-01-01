"""Managed content: the manifest of what countersign writes into a repository, rendering, the four
ownership classes, and the lock (design 0003, "Repository files, by ownership").

- managed:  countersign owns the whole file; replaced only when unchanged since the lock.
- block:    countersign owns a marked region of a file the project otherwise owns.
- entries:  countersign owns one hook entry in a JSON settings file (no custom marker keys, so
            strict harness schemas stay valid); every other entry is the project's.
- seeded:   created once if missing, then the project's; never in the lock.

Templates are plain files under `templates/`, rendered with `string.Template` using the `@@`
delimiter (`@@{project_name}`): `$` is everywhere in the shell and Actions content they hold. There
is no logic in templates. The vendored guard and ADR script are the package's own modules, so they
are never duplicated.
"""

from __future__ import annotations

import hashlib
import json
import re
import string
from dataclasses import dataclass
from importlib import resources

from countersign.project import ProjectConfig

MANAGED, BLOCK, ENTRIES, SEEDED = "managed", "block", "entries", "seeded"
LOCK_FILE = ".countersign.lock"
LOCK_VERSION = 1


class TemplateError(Exception):
    """A template or a managed region cannot be rendered or applied as-is (never guessed around)."""


class _Template(string.Template):
    delimiter = "@@"


@dataclass(frozen=True)
class Entry:
    path: str  # destination, relative to the repository root
    kind: str  # MANAGED | BLOCK | ENTRIES | SEEDED
    module: str
    source: str  # "templates/<...>" resource, "pkg:<module file>", or "entries:<format>"
    block: str | None = None  # block id (BLOCK)
    seed: str | None = None  # template for the whole file when it does not exist yet (BLOCK)
    engine: str | None = None  # only rendered for this [guard] engine
    executable: bool = False


def _variants(path: str, kind: str, module: str, source: str, **kw) -> list[Entry]:
    return [Entry(path, kind, module, source.format(engine=e), engine=e, **kw) for e in ("vendored", "installed")]


MANIFEST: tuple[Entry, ...] = (
    # core
    Entry(".githooks/commit-msg", MANAGED, "core", "templates/managed/.githooks/commit-msg", executable=True),
    Entry(".githooks/pre-push", MANAGED, "core", "templates/managed/.githooks/pre-push", executable=True),
    Entry("scripts/install-hooks.sh", MANAGED, "core", "templates/managed/scripts/install-hooks.sh", executable=True),
    Entry("tools/countersign/guard.py", MANAGED, "core", "pkg:guard.py"),
    Entry("AGENTS.md", BLOCK, "core", "templates/blocks/AGENTS.md/core-rules.md", block="core-rules",
          seed="templates/seeds/AGENTS.md"),
    Entry(".github/CODEOWNERS", BLOCK, "core", "templates/blocks/.github/CODEOWNERS/maintainers.txt",
          block="maintainers"),
    Entry("CONTRIBUTING.md", BLOCK, "core", "templates/blocks/CONTRIBUTING.md/contributing.md", block="contributing",
          seed="templates/seeds/CONTRIBUTING.md"),
    Entry(".gitignore", BLOCK, "core", "templates/blocks/gitignore/local.txt", block="local"),
    Entry("CLAUDE.md", SEEDED, "core", "templates/seeds/CLAUDE.md"),
    Entry(".github/pull_request_template.md", SEEDED, "core", "templates/seeds/.github/pull_request_template.md"),
    Entry("docs/status.md", SEEDED, "core", "templates/seeds/docs/status.md"),
    Entry("docs/design/README.md", SEEDED, "core", "templates/seeds/docs/design/README.md"),
    Entry("docs/design/TEMPLATE.md", SEEDED, "core", "templates/seeds/docs/design/TEMPLATE.md"),
    Entry("scripts/check.sh", SEEDED, "core", "templates/seeds/scripts/check.sh", executable=True),
    # adr
    Entry(".github/workflows/adr-accept.yml", MANAGED, "adr", "templates/managed/.github/workflows/adr-accept.yml"),
    Entry("tools/countersign/accept.py", MANAGED, "adr", "pkg:accept.py", executable=True),
    Entry("docs/adr/0000-template.md", MANAGED, "adr", "templates/managed/docs/adr/0000-template.md"),
    Entry("docs/adr/README.md", SEEDED, "adr", "templates/seeds/docs/adr/README.md"),
    # ci
    Entry(".github/workflows/countersign.yml", MANAGED, "ci", "templates/managed/.github/workflows/countersign.yml"),
    Entry("tools/countersign/policy.py", MANAGED, "ci", "pkg:policy.py"),
    # harnesses
    *_variants(".pi/extensions/countersign.ts", MANAGED, "harness:pi",
               "templates/managed/.pi/extensions/countersign.{engine}.ts"),
    *_variants(".claude/settings.json", ENTRIES, "harness:claude", "entries:claude:templates/entries/claude.{engine}.json"),
    *_variants(".agents/hooks.json", ENTRIES, "harness:antigravity",
               "entries:antigravity:templates/entries/antigravity.{engine}.json"),
)


def selected(project: ProjectConfig) -> list[Entry]:
    """The entries for this repository: its modules and guard engine, minus ejected paths."""
    return [
        e for e in MANIFEST
        if e.module in project.modules and e.engine in (None, project.engine) and e.path not in project.ejected
    ]


# --- Rendering ---------------------------------------------------------------------------------


_SOURCE_ROOT = None  # a checkout's src/countersign, set by `update --from-source` (human-only)


def use_source(path) -> None:
    """Render from `path` (a checkout's `src/countersign`) instead of the installed package."""
    global _SOURCE_ROOT
    _SOURCE_ROOT = path


def _resource(name: str) -> str:
    root = _SOURCE_ROOT if _SOURCE_ROOT is not None else resources.files("countersign")
    try:
        return root.joinpath(*name.split("/")).read_text(encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError):
        raise TemplateError(f"countersign package is missing {name}") from None


def render_text(text: str, variables: dict[str, str], where: str) -> str:
    try:
        return _Template(text).substitute(variables)
    except (KeyError, ValueError) as exc:
        raise TemplateError(f"{where}: unknown or malformed template variable {exc}") from None


def _source(entry: Entry) -> str:
    src = entry.source
    if src.startswith("pkg:"):
        return _resource(src[4:])
    if src.startswith("entries:"):
        return _resource(src.split(":", 2)[2])
    return _resource(src)


def render(entry: Entry, project: ProjectConfig) -> str:
    """What countersign owns for `entry`: the whole file (managed, seeded), the block body (block),
    or the hook fragment as canonical JSON (entries). Package modules are copied verbatim."""
    raw = _source(entry)
    if entry.source.startswith("pkg:"):
        return raw
    text = render_text(raw, project.variables(), entry.source)
    if entry.kind == ENTRIES:
        return canonical_json(json.loads(text))
    return text


def canonical_json(obj: object) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- Blocks ------------------------------------------------------------------------------------


def _style(path: str) -> tuple[str, str]:
    if path.endswith(".md"):
        return "<!-- ", " -->"
    return "# ", ""


def markers(path: str, block_id: str) -> tuple[str, str]:
    pre, post = _style(path)
    return (f"{pre}countersign:begin {block_id} (managed by countersign: change .countersign.toml or "
            f"upstream, not here){post}", f"{pre}countersign:end {block_id}{post}")


def _find(text: str, path: str, block_id: str) -> tuple[int, int] | None:
    pre, _ = _style(path)
    begin_re = re.compile(rf"^{re.escape(pre)}countersign:begin {re.escape(block_id)}\b")
    end_re = re.compile(rf"^{re.escape(pre)}countersign:end {re.escape(block_id)}\b")
    lines = text.splitlines()
    begins = [i for i, line in enumerate(lines) if begin_re.match(line)]
    ends = [i for i, line in enumerate(lines) if end_re.match(line)]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        where = ", ".join(f"begin at line {i + 1}" for i in begins) or "no begin marker"
        where += "; " + (", ".join(f"end at line {i + 1}" for i in ends) or "no end marker")
        raise TemplateError(f"{path}: countersign block {block_id!r} markers are broken ({where}); fix them by hand")
    return begins[0], ends[0]


def extract_block(text: str, path: str, block_id: str) -> str | None:
    found = _find(text, path, block_id)
    if found is None:
        return None
    lines = text.splitlines(keepends=True)
    return "".join(lines[found[0] + 1: found[1]])


def wrap_block(path: str, block_id: str, body: str) -> str:
    begin, end = markers(path, block_id)
    return f"{begin}\n{body if body.endswith(chr(10)) else body + chr(10)}{end}\n"


def apply_block(existing: str | None, entry: Entry, body: str, project: ProjectConfig) -> str:
    """The file with the block set to `body`: seeded from `entry.seed` when the file is missing,
    appended when it has no block yet, replaced in place otherwise."""
    assert entry.block
    block = wrap_block(entry.path, entry.block, body)
    if existing is None:
        if entry.seed:
            seed = render_text(_resource(entry.seed).replace(f"@@{{block:{entry.block}}}", "\0BLOCK\0"),
                               project.variables(), entry.seed)
            return seed.replace("\0BLOCK\0\n", block).replace("\0BLOCK\0", block)
        return block
    found = _find(existing, entry.path, entry.block)
    if found is None:
        sep = "" if not existing or existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "\n\n")
        return existing + sep + block
    lines = existing.splitlines(keepends=True)
    return "".join(lines[: found[0]]) + block + "".join(lines[found[1] + 1:])


# --- JSON hook entries ----------------------------------------------------------------------------

_OURS = re.compile(r"countersign guard |tools/countersign/guard\.py")


def _load_json(existing: str | None, path: str) -> dict:
    if existing is None or not existing.strip():
        return {}
    try:
        data = json.loads(existing)
    except ValueError as exc:
        raise TemplateError(f"{path} is not valid JSON ({exc}); fix it by hand, countersign never overwrites it") from None
    if not isinstance(data, dict):
        raise TemplateError(f"{path}: expected a JSON object")
    return data


def _entries_format(entry: Entry) -> str:
    return entry.source.split(":", 2)[1]


def _claude_list(data: dict, path: str, create: bool) -> list | None:
    hooks = data.get("hooks")
    if hooks is None and create:
        hooks = data["hooks"] = {}
    if not isinstance(hooks, dict) and hooks is not None:
        raise TemplateError(f"{path}: 'hooks' must be an object")
    if hooks is None:
        return None
    pre = hooks.get("PreToolUse")
    if pre is None and create:
        pre = hooks["PreToolUse"] = []
    if pre is not None and not isinstance(pre, list):
        raise TemplateError(f"{path}: 'hooks.PreToolUse' must be a list")
    return pre


def _is_ours(item: object) -> bool:
    return bool(_OURS.search(json.dumps(item)))


def extract_entries(existing: str | None, entry: Entry) -> str | None:
    """countersign's hook fragment in the file, as canonical JSON, or None."""
    data = _load_json(existing, entry.path)
    if _entries_format(entry) == "claude":
        ours = [i for i in (_claude_list(data, entry.path, create=False) or []) if _is_ours(i)]
        if len(ours) > 1:
            raise TemplateError(f"{entry.path}: several countersign hook entries; remove the extras by hand")
        return canonical_json(ours[0]) if ours else None
    return canonical_json(data["countersign"]) if "countersign" in data else None


def apply_entries(existing: str | None, entry: Entry, fragment: str) -> str:
    """The settings file with countersign's hook entry set to `fragment`; every other key and hook
    is kept as it was."""
    data = _load_json(existing, entry.path)
    value = json.loads(fragment)
    if _entries_format(entry) == "claude":
        pre = _claude_list(data, entry.path, create=True)
        assert pre is not None
        pre[:] = [value, *(i for i in pre if not _is_ours(i))]
    else:
        data["countersign"] = value
    return canonical_json(data)


# --- Owned content and the lock -----------------------------------------------------------------


def owned(existing: str | None, entry: Entry) -> str | None:
    """The part of the file countersign owns, as it is in the working tree (None when absent)."""
    if existing is None:
        return None
    if entry.kind == BLOCK:
        assert entry.block
        return extract_block(existing, entry.path, entry.block)
    if entry.kind == ENTRIES:
        return extract_entries(existing, entry)
    return existing


@dataclass(frozen=True)
class LockEntry:
    path: str
    kind: str
    sha256: str
    block: str | None = None


def build_lock(version: str, items: list[tuple[Entry, str]]) -> str:
    """The lock for what was written: one hash per managed file, block or hook entry."""
    rows = sorted(
        ({"path": e.path, "kind": e.kind, **({"block": e.block} if e.block else {}), "sha256": sha256(content)}
         for e, content in items if e.kind != SEEDED),
        key=lambda r: (r["path"], r.get("block") or ""),
    )
    return json.dumps({"lock_version": LOCK_VERSION, "countersign": version, "files": rows}, indent=2) + "\n"


def parse_lock(text: str) -> tuple[str, dict[tuple[str, str | None], LockEntry]]:
    try:
        data = json.loads(text)
        if data.get("lock_version") != LOCK_VERSION:
            raise TemplateError(f"{LOCK_FILE}: unsupported lock_version {data.get('lock_version')!r}")
        rows = {
            (r["path"], r.get("block")): LockEntry(r["path"], r["kind"], r["sha256"], r.get("block"))
            for r in data["files"]
        }
        return str(data["countersign"]), rows
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise TemplateError(f"{LOCK_FILE} is not a valid countersign lock ({exc})") from None


def selftest() -> int:
    """Render every manifest entry for a sample project (both engines): catches missing package data."""
    from countersign.project import ProjectConfig

    count = 0
    for engine in ("vendored", "installed"):
        p = ProjectConfig(countersign="0.0.0", name="selftest", maintainers=("alice",), engine=engine)
        for e in selected(p):
            body = render(e, p)
            if e.kind == BLOCK:
                apply_block(None, e, body, p)
            count += 1
    return count
