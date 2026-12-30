"""The commit/push lock: agent commits may not change protected repository paths (design 0004 R11).

The guard checks tool calls, so a script or a subprocess can get around it. Every write still ends
in a commit, so `git agent commit` (early feedback) and `git agent-push` (the authoritative local
gate: nothing an agent commits leaves the machine any other way) check the commits themselves.

Protected paths come from the **default branch's** policy file, never from the branch being pushed,
so a branch cannot unlock itself:
- guard paths (`no-guard-tampering`): the harness adapters, git hooks, the policy file,
  `[guard] extra_engines` and, with the vendored engine, `tools/countersign/`. Never overridable.
- `[guard] locked_paths` (`no-locked-path-change`): a signed `countersign override` allows changes.

A change is accepted without an override only when the result is exactly what `countersign update`
(the installed tool, without --force) writes for the default branch: the update is replayed on a
scratch copy and compared by mode and blob id. A repository whose default branch has no policy file
has not adopted countersign yet, so nothing is locked there and `countersign adopt` can be committed.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from countersign import guard, update
from countersign import templating as t
from countersign.project import POLICY_FILE, ProjectConfig, ProjectConfigError, parse_project

GUARD_RULE = "no-guard-tampering"
LOCKED_RULE = "no-locked-path-change"
VENDORED_GUARD_DIR = "tools/countersign"

State = tuple[str, str] | None  # (git mode, blob id); None when the path does not exist


class LockError(Exception):
    """The change is refused, or cannot be checked (callers fail closed)."""


@dataclass(frozen=True)
class Refusal:
    path: str
    rule: str


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    res = subprocess.run(["git", "-C", str(root), *args], input=data, capture_output=True, check=False)
    if res.returncode != 0:
        raise LockError(f"git {args[0]} failed: {res.stderr.decode('utf-8', 'replace').strip()}")
    return res.stdout


def _try(root: Path, *args: str) -> str | None:
    try:
        return _git(root, *args).decode("utf-8", "surrogateescape").strip()
    except LockError:
        return None


def repo_root() -> Path:
    return Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").decode().rstrip("\n"))


def tree_state(root: Path, commit: str, path: str) -> State:
    out = _git(root, "--literal-pathspecs", "ls-tree", "-z", "--full-tree", commit, "--", path)
    if not out:
        return None
    mode, _, oid = out.split(b"\t", 1)[0].decode().split(" ")
    return mode, oid


def index_state(root: Path, path: str) -> State:
    out = _git(root, "--literal-pathspecs", "ls-files", "-s", "-z", "--", path)
    for row in out.split(b"\0"):
        meta, _, name = row.partition(b"\t")
        if name == os.fsencode(path):
            mode, oid, _stage = meta.decode().split(" ")
            return mode, oid
    return None


def worktree_state(root: Path, path: str) -> State:
    full = root / path
    if full.is_symlink():
        oid = _git(root, "hash-object", "--stdin", data=os.fsencode(os.readlink(full)))
        return "120000", oid.decode().strip()
    if not full.is_file():
        return None
    oid = _git(root, "hash-object", "--", path).decode().strip()
    return ("100755" if full.stat().st_mode & 0o100 else "100644"), oid


def load_policy(root: Path, ref: str) -> ProjectConfig | None:
    """The policy on `ref`, or None when it has none (not adopted yet)."""
    state = tree_state(root, ref, POLICY_FILE)
    if state is None:
        return None
    try:
        return parse_project(tomllib.loads(_git(root, "cat-file", "blob", state[1]).decode("utf-8")))
    except (ProjectConfigError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise LockError(f"{POLICY_FILE} on {ref} cannot be read ({exc}); a human fixes it") from None


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def rule_for(path: str, policy: ProjectConfig) -> str | None:
    """The rule protecting `path`, with the same precedence as the guard: a locked path that is, is
    inside, or contains a guard path is a guard path."""
    guarded = [*guard.REPO_ADAPTER_DIRS, guard.REPO_POLICY_FILE, *policy.extra_engines]
    if policy.engine == "vendored":
        guarded.append(VENDORED_GUARD_DIR)
    locked = [os.path.normpath(p) for p in policy.locked_paths]
    guarded += [p for p in locked if p == "." or any(_under(g, (p,)) for g in guarded)]
    if "." in guarded or _under(path, guarded):
        return GUARD_RULE
    return LOCKED_RULE if _under(path, locked) else None


def generated(root: Path, ref: str) -> dict[str, State]:
    """What `countersign update` would leave at every path it manages, starting from `ref`. Empty
    when the installed tool cannot update it (for example, it is older than the pinned version)."""
    lock_state = tree_state(root, ref, t.LOCK_FILE)
    if lock_state is None:
        return {}
    try:
        _, rows = t.parse_lock(_git(root, "cat-file", "blob", lock_state[1]).decode("utf-8"))
        paths = {POLICY_FILE, t.LOCK_FILE, *(e.path for e in t.MANIFEST), *(path for path, _ in rows)}
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            for path in paths:
                state = tree_state(root, ref, path)
                if state is None or state[0] not in ("100644", "100755"):
                    continue
                dest = scratch / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(_git(root, "cat-file", "blob", state[1]))
                dest.chmod(0o755 if state[0] == "100755" else 0o644)
            update.run_update(scratch, require_clean=False)
            out: dict[str, State] = {}
            for path in paths:
                dest = scratch / path
                if not dest.is_file():
                    out[path] = None
                    continue
                oid = _git(root, "hash-object", "--stdin", data=dest.read_bytes()).decode().strip()
                out[path] = ("100755" if dest.stat().st_mode & 0o100 else "100644"), oid
            return out
    except (update.UpdateError, t.TemplateError, ProjectConfigError, UnicodeDecodeError):
        return {}


def refusals(root: Path, ref: str, changes: dict[str, list[State]], unchanged_in: Iterable[str]) -> list[Refusal]:
    """The changed paths that are not allowed. `ref` is the default branch; `changes` maps each path
    to the states it would have; a state already present in one of the `unchanged_in` commits (or on
    `ref`) is not a change made by the agent."""
    policy = load_policy(root, ref)
    if policy is None:
        return []
    known = tuple(dict.fromkeys((ref, *unchanged_in)))
    allowed: dict[str, State] | None = None
    out: list[Refusal] = []
    for path, states in sorted(changes.items()):
        rule = rule_for(path, policy)
        if rule is None:
            continue
        ok = {tree_state(root, c, path) for c in known}
        if all(s in ok for s in states):
            continue
        if allowed is None:
            allowed = generated(root, ref)
        if path in allowed:
            ok.add(allowed[path])
        if not all(s in ok for s in states):
            out.append(Refusal(path, rule))
    if any(r.rule == LOCKED_RULE for r in out):
        ctx = guard.build_context(cwd=str(root))
        for rule, oid in guard.active_overrides({LOCKED_RULE}, ctx).items():
            guard._audit_use(ctx, rule, oid, "git agent")
            out = [r for r in out if r.rule != rule]
    return out


def message(found: list[Refusal]) -> str:
    lines = ["refusing to change protected paths (design 0004 R11):"]
    lines += [f"  - {r.path} [{r.rule}]" for r in found]
    lines.append("Only the unmodified output of `countersign update` is accepted from an agent. Otherwise a human "
                 "makes and commits the change.")
    if any(r.rule == LOCKED_RULE for r in found):
        lines.append(f"For [{LOCKED_RULE}] paths a human can also run `countersign override {LOCKED_RULE} --for 30m "
                     "--reason ...`; it must still be active when the branch is pushed.")
    return "\n".join(lines)


def check_push(ref: str, anchor: str, commits: list[str]) -> None:
    """Refuse the agent's unpublished `commits` (oldest first, on top of `anchor`) when their result
    changes a protected path. Commits signed by others are not the agent's changes."""
    if not commits:
        return
    root = repo_root()
    head = commits[-1]
    touched: set[str] = set()
    for c in commits:
        raw = _git(root, "diff-tree", "-r", "-z", "--root", "--no-commit-id", "--no-renames", "--name-only", c)
        touched |= {os.fsdecode(p) for p in raw.split(b"\0") if p}
    base = _try(root, "merge-base", ref, head)
    found = refusals(root, ref, {p: [tree_state(root, head, p)] for p in touched},
                     [anchor, *([base] if base else [])])
    if found:
        raise LockError(message(found))


def default_ref(root: Path, remote: str) -> str:
    """The local tracking ref of the default branch (no network); HEAD when there is none yet."""
    ref = _try(root, "symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD") or f"{remote}/main"
    return ref if _try(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") else "HEAD"


def check_commit(args: list[str], remote: str) -> None:
    """Refuse `git commit <args>` when it would change a protected path. Git itself says what would be
    committed (`--dry-run`), so `-a`, `--amend` and pathspecs work. Interactive selection (`-p`) and
    anything git rejects are left to git and to the push check."""
    if any(a in ("-p", "--patch", "--interactive") for a in args):
        return
    root = repo_root()
    if _try(root, "rev-parse", "--verify", "--quiet", "HEAD") is None:
        return  # the first commit of a new repository
    res = subprocess.run(["git", "-c", "status.renames=false", "commit", "--dry-run", "--porcelain", "-z", *args],
                         stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if res.returncode != 0:
        return
    paths = [os.fsdecode(row[3:]) for row in res.stdout.split(b"\0") if row and row[:1] not in (b" ", b"?", b"!")]
    # The content committed is the index's or the working tree's, depending on the arguments: both
    # must be acceptable.
    changes = {p: [index_state(root, p), worktree_state(root, p)] for p in paths}
    ref = default_ref(root, remote)
    base = _try(root, "merge-base", ref, "HEAD")
    found = refusals(root, ref, changes, ["HEAD", *([base] if base else [])])
    if found:
        raise LockError(message(found))
