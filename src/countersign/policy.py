"""countersign CI policy check (design 0004, L3): runs on every pull request with a read-only token.

Rules:
  R1   every commit is Verified and attributable (classification below);
  R3   every commit is signed off (DCO) by its author;
  R4   the PR title is a Conventional Commit (it becomes the squash subject);
  R11  content countersign manages (`.countersign.lock`) is not edited by hand (see `check_drift`);
  R12  ADRs are never marked Accepted by hand (only by the adr-accept automation's commits).

R1 classification, against `[agents] accepted_bots` from the **base branch's** `.countersign.toml`
(a PR cannot authorize its own bot):

  author                       committer          verified  result
  accepted bot                 web-flow           yes       agent commit
  github-actions[bot]          web-flow           yes       ADR acceptance (only if it touches docs/adr/ only)
  human                        same human         yes       human commit
  human                        web-flow           yes       human web or API edit
  accepted bot                 human              yes       human-rewritten agent commit (pass, noted)
  human                        another human      yes       human-rewritten human commit (pass, noted)
  human                        bot                -         FAIL: an agent rewrote a human's commit
  unknown bot                  -                  -         FAIL: unknown agent
  no GitHub account            -                  -         FAIL: unattributable author
  -                            -                  no        FAIL: unverified

Commit metadata (users, verification) comes from the GitHub API; changed files and diffs come from
the local checkout. This script and the policy it applies come from the base branch (the workflow
extracts them), and it never runs code from the PR. Changed files being local, a 250-commit PR costs at most 3 API calls. PRs with more than 250 commits fail
outright, because the commits endpoint silently truncates at 250.

Standard library only. Exit codes: 0 pass, 1 policy failure, 2 usage or environment error.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

MAX_COMMITS = 250
WEB_FLOW = "web-flow"
ACTIONS_BOT = "github-actions[bot]"
ADR_DIR = "docs/adr/"
CONVENTIONAL = re.compile(
    r"^(?:feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(?:\([\w./,-]+\))?!?: \S"
)
_SIGNOFF = re.compile(r"^Signed-off-by: .* <([^>]+)>\s*$", re.MULTILINE)
_ADR_FILE = re.compile(r"^docs/adr/(?!0000-)\d{4}-[a-z0-9-]+\.md$")
_MANUAL_ACCEPT = re.compile(r"^\+- \*\*Status:\*\* Accepted\b|^\+## Amendment \([^)\n]*#\d+\)", re.MULTILINE)


@dataclass(frozen=True)
class Verdict:
    sha: str
    rule: str  # "R1", "R3", "R12"
    ok: bool
    cls: str
    detail: str = ""


def _login(user: object) -> str | None:
    return str(user.get("login")) if isinstance(user, dict) and user.get("login") else None


def _is_bot(user: object) -> bool:
    login = _login(user) or ""
    return login.endswith("[bot]") or (isinstance(user, dict) and user.get("type") == "Bot")


def classify(commit: dict, accepted_bots: set[str], files: list[str]) -> Verdict:
    """R1 for one commit object from `GET /repos/{o}/{r}/pulls/{n}/commits`."""
    sha = str(commit.get("sha", ""))[:12]
    meta = commit.get("commit") or {}
    verification = meta.get("verification") or {}
    author, committer = commit.get("author"), commit.get("committer")
    a, c = _login(author), _login(committer)
    who = f"author {a or meta.get('author', {}).get('email', '?')}, committer {c or meta.get('committer', {}).get('email', '?')}"
    if not verification.get("verified"):
        return Verdict(sha, "R1", False, "unverified", f"{who}; reason: {verification.get('reason', 'unknown')}")
    if a is None:
        return Verdict(sha, "R1", False, "unattributable", f"the author email is not linked to a GitHub account ({who})")
    if _is_bot(author):
        if a == ACTIONS_BOT and c == WEB_FLOW:
            outside = [f for f in files if not f.startswith(ADR_DIR)]
            if outside:
                return Verdict(sha, "R1", False, "github-actions outside docs/adr",
                               f"github-actions[bot] may only change {ADR_DIR}; touched {', '.join(outside[:5])}")
            return Verdict(sha, "R1", True, "ADR acceptance", who)
        if a not in accepted_bots:
            return Verdict(sha, "R1", False, "unknown agent",
                           f"{a} is not in [agents] accepted_bots of the base branch's .countersign.toml; "
                           "add it in a separate PR reviewed by a maintainer")
        if c == WEB_FLOW:
            return Verdict(sha, "R1", True, "agent commit", who)
        if c and not _is_bot(committer):
            return Verdict(sha, "R1", True, "human-rewritten agent commit", who)
        return Verdict(sha, "R1", False, "unexpected committer", who)
    if c and _is_bot(committer):
        return Verdict(sha, "R1", False, "agent rewrote a human commit", f"{who}; ask the author to re-sign it")
    if c == a:
        return Verdict(sha, "R1", True, "human commit", who)
    if c == WEB_FLOW:
        return Verdict(sha, "R1", True, "human web or API edit", who)
    if c:
        return Verdict(sha, "R1", True, "human-rewritten human commit", who)
    return Verdict(sha, "R1", False, "unattributable", f"the committer is not linked to a GitHub account ({who})")


def check_dco(commit: dict) -> Verdict:
    """R3: a `Signed-off-by:` trailer with the commit author's email."""
    sha = str(commit.get("sha", ""))[:12]
    meta = commit.get("commit") or {}
    email = str((meta.get("author") or {}).get("email", "")).lower()
    signed = {m.lower() for m in _SIGNOFF.findall(str(meta.get("message", "")))}
    if email and email in signed:
        return Verdict(sha, "R3", True, "signed off")
    return Verdict(sha, "R3", False, "missing sign-off",
                   f"no 'Signed-off-by: ... <{email}>' trailer (commit with -s, or `git agent commit`)")


def check_title(title: str) -> tuple[bool, str]:
    """R4: the squash commit's subject."""
    if CONVENTIONAL.match(title or ""):
        return True, title
    return False, f"PR title {title!r} is not a Conventional Commit (type(scope): summary)"


def check_manual_accept(sha: str, cls: str, adr_patch: str) -> Verdict | None:
    """R12: added `Accepted` status lines or accepted amendment headings in ADR files, outside the
    automation's commits."""
    if cls == "ADR acceptance" or not _MANUAL_ACCEPT.search(adr_patch):
        return None
    return Verdict(sha[:12], "R12", False, "manual ADR acceptance",
                   "ADRs start Proposed; adr-accept.yml marks them Accepted on a maintainer's approval")


# --- R11: managed content -------------------------------------------------------------------------

POLICY_FILE = ".countersign.toml"
LOCK_FILE = ".countersign.lock"
ADAPTER_DIRS = (".agents", ".claude", ".pi", ".githooks")
OWN_SOURCE = "src/countersign/templating.py"  # only in countersign's own repository
_OURS = re.compile(r"countersign guard |tools/countersign/guard\.py")
_ABSENT = "absent"


def _toml(text: str | None) -> dict:
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - CI runners have Python 3.11+
        sys.exit("countersign policy: Python 3.11+ is required")
    return tomllib.loads(text) if text else {}


def _canonical(obj: object) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def owned_hash(text: str | None, path: str, kind: str, block: str | None) -> str:
    """The lock hash of what countersign owns in a file: all of it, one block, or its hook entry.
    Mirrors `countersign.templating.owned` (this file is vendored alone). Content that cannot be
    read, such as broken block markers, gets a value no lock contains, so it counts as changed."""
    if text is None:
        return _ABSENT
    if kind == "block":
        pre = "<!-- " if path.endswith(".md") else "# "
        lines = text.splitlines(keepends=True)
        begins = [i for i, ln in enumerate(lines) if re.match(rf"{re.escape(pre)}countersign:begin {re.escape(block or '')}\b", ln)]
        ends = [i for i, ln in enumerate(lines) if re.match(rf"{re.escape(pre)}countersign:end {re.escape(block or '')}\b", ln)]
        if not begins and not ends:
            return _ABSENT
        if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
            return "broken markers"
        text = "".join(lines[begins[0] + 1: ends[0]])
    elif kind == "entries":
        try:
            data = json.loads(text)
            if path.startswith(".claude/"):
                ours = [i for i in data.get("hooks", {}).get("PreToolUse", []) if _OURS.search(json.dumps(i))]
                if len(ours) != 1:
                    return _ABSENT if not ours else "several hook entries"
                text = _canonical(ours[0])
            elif "countersign" in data:
                text = _canonical(data["countersign"])
            else:
                return _ABSENT
        except (ValueError, AttributeError, TypeError):
            return "unreadable"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _lock_rows(text: str | None) -> dict[tuple[str, str | None], dict]:
    return {(r["path"], r.get("block")): r for r in json.loads(text)["files"]} if text else {}


def _render_inputs(policy: dict) -> dict:
    """The settings that decide what countersign writes. Changing one is a reviewed policy change,
    and the only reason for managed content to change in an adopting repository."""
    return {
        "countersign": policy.get("countersign"),
        "modules": policy.get("modules"),
        "ejected": policy.get("ejected") or [],
        "project": policy.get("project"),
        "engine": (policy.get("guard") or {}).get("engine", "vendored"),
    }


def check_drift(
    old: Callable[[str], str | None], new: Callable[[str], str | None], changed: list[str],
    modes_changed: list[str],
) -> tuple[list[Verdict], list[str]]:
    """R11 for the whole PR: `old` and `new` read a file at the merge base and at the PR head,
    `changed` lists the paths the PR changes, `modes_changed` those whose file mode changes.

    Managed content (and the lock) may only change together with the settings it is rendered from,
    except in countersign's own repository, whose tests compare it with the templates in the same PR.
    Changed content must also match the PR's lock. Returns (failures, notes for the reviewer)."""
    old_text, new_text = old(POLICY_FILE), new(POLICY_FILE)
    old_lock, new_lock = old(LOCK_FILE), new(LOCK_FILE)
    if old_text is None or old_lock is None:
        return [], ["R11: the base has no countersign policy and lock yet (first adoption); review the managed files."]
    if new_text is None or new_lock is None:
        return [Verdict("PR", "R11", False, "countersign removed",
                        f"the PR deletes {POLICY_FILE if new_text is None else LOCK_FILE}")], []
    old_policy, new_policy = _toml(old_text), _toml(new_text)
    before, after = _lock_rows(old_lock), _lock_rows(new_lock)
    guard_cfg = old_policy.get("guard") or {}
    own_repo = guard_cfg.get("engine") == "installed" and old(OWN_SOURCE) is not None
    allowed = own_repo or _render_inputs(old_policy) != _render_inputs(new_policy)
    ejected = set(new_policy.get("ejected") or [])

    failures: list[Verdict] = []
    updated: list[str] = []
    for key in sorted({*before, *after}, key=lambda k: (k[0], k[1] or "")):
        path, block = key
        row = after.get(key) or before[key]
        name = path + (f" [{block}]" if block else "")
        was = owned_hash(old(path), path, row["kind"], block)
        now = owned_hash(new(path), path, row["kind"], block)
        if was == now and path not in modes_changed:
            if key in before and key not in after and path not in ejected and now != _ABSENT:
                failures.append(Verdict("PR", "R11", False, "lock entry removed", f"{name} is still managed"))
            elif key in after and after[key] != before.get(key) and now != after[key]["sha256"]:
                failures.append(Verdict("PR", "R11", False, "content does not match the lock",
                                        f"{name}: its lock entry changes, but not to match the file"))
            continue
        if path in ejected:
            updated.append(f"{name} (ejected)")
        elif not allowed:
            failures.append(Verdict("PR", "R11", False, "managed content edited",
                                    f"{name}: change it upstream, or `countersign eject {path}`"))
        elif key in after and now != after[key]["sha256"]:
            failures.append(Verdict("PR", "R11", False, "content does not match the lock",
                                    f"{name}: run `countersign update` instead of editing it"))
        elif key not in after and now != _ABSENT:
            failures.append(Verdict("PR", "R11", False, "content missing from the lock", name))
        else:
            updated.append(name)
    if old_lock != new_lock and not allowed:
        failures.append(Verdict("PR", "R11", False, "lock edited",
                                f"{LOCK_FILE} changes, but no setting it is generated from does"))

    notes = [f"R11: countersign updates {name}" for name in updated]
    guarded = [*ADAPTER_DIRS, POLICY_FILE, *(guard_cfg.get("extra_engines") or []), *(guard_cfg.get("locked_paths") or [])]
    protected = [f for f in changed if any(f == g or f.startswith(g.rstrip("/") + "/") for g in guarded)]
    notes += [f"Protected path changed, review it closely: {f}" for f in protected]
    return failures, notes


@dataclass
class Report:
    title_ok: bool = True
    title_detail: str = ""
    verdicts: list[Verdict] = field(default_factory=list)
    fatal: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.fatal and self.title_ok and all(v.ok for v in self.verdicts)

    def summary(self) -> str:
        lines = ["## countersign policy", ""]
        if self.fatal:
            return "\n".join([*lines, f"**FAIL:** {self.fatal}", ""])
        lines.append(f"- R4 PR title: {'pass' if self.title_ok else 'FAIL: ' + self.title_detail}")
        failed = [v for v in self.verdicts if not v.ok]
        lines += [f"- {len(failed)} failing check(s)" if failed else "- all commits pass", "",
                  "| commit | rule | result | class | detail |", "| --- | --- | --- | --- | --- |"]
        for v in self.verdicts:
            detail = v.detail.replace("|", "\\|")
            lines.append(f"| `{v.sha}` | {v.rule} | {'pass' if v.ok else '**FAIL**'} | {v.cls} | {detail} |")
        if self.notes:
            lines += ["", "### For the reviewer", "", *(f"- {n}" for n in self.notes)]
        return "\n".join(lines) + "\n"


def evaluate(
    pr: dict,
    commits: list[dict],
    accepted_bots: set[str],
    files_of: Callable[[str], list[str]],
    adr_patch_of: Callable[[str], str],
) -> Report:
    report = Report()
    if int(pr.get("commits", len(commits))) > MAX_COMMITS:
        report.fatal = (f"this PR has {pr['commits']} commits; at most {MAX_COMMITS} can be checked "
                        "(GitHub's commit list truncates). Split it.")
        return report
    report.title_ok, report.title_detail = check_title(str(pr.get("title", "")))
    for c in commits:
        sha = str(c.get("sha", ""))
        files = files_of(sha)
        r1 = classify(c, accepted_bots, files)
        report.verdicts.append(r1)
        report.verdicts.append(check_dco(c))
        if any(_ADR_FILE.match(f) for f in files):
            r12 = check_manual_accept(sha, r1.cls, adr_patch_of(sha))
            if r12:
                report.verdicts.append(r12)
    return report


# --- GitHub Actions entry point -----------------------------------------------------------------


def _git(*args: str) -> str:
    res = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {res.stderr.strip()}")
    return res.stdout


def files_from_git(sha: str) -> list[str]:
    return [f for f in _git("diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha).splitlines() if f]


def adr_patch_from_git(sha: str) -> str:
    return _git("show", "--format=", "--unified=0", sha, "--", "docs/adr/")


def fetch_commits(repo: str, number: int, token: str, api: str = "https://api.github.com") -> list[dict]:
    commits: list[dict] = []
    for page in range(1, MAX_COMMITS // 100 + 2):
        req = urllib.request.Request(
            f"{api}/repos/{repo}/pulls/{number}/commits?per_page=100&page={page}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "countersign-policy"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            batch = json.loads(resp.read())
        commits.extend(batch)
        if len(batch) < 100:
            break
    return commits


def accepted_bots_from(policy_text: str | None) -> set[str]:
    bots = (_toml(policy_text).get("agents") or {}).get("accepted_bots") or []
    return {b for b in bots if isinstance(b, str)}


def read_at(commit: str) -> Callable[[str], str | None]:
    """Reads files at `commit` (None when absent). Undecodable bytes are kept distinguishable."""
    def read(path: str) -> str | None:
        if not _git("ls-tree", "--full-tree", commit, "--", path).strip():
            return None
        res = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, check=False)
        return res.stdout.decode("utf-8", "backslashreplace") if res.returncode == 0 else None
    return read


def changes_between(base: str, head: str) -> tuple[list[str], list[str]]:
    """(paths changed, paths whose mode changed)."""
    parts = _git("diff-tree", "-r", "-z", "--no-renames", base, head).split("\0")
    changed, modes = [], []
    for meta, path in zip(parts[::2], parts[1::2], strict=False):
        old_mode, new_mode = meta.lstrip(":").split(" ")[:2]
        changed.append(path)
        if old_mode != new_mode and "000000" not in (old_mode, new_mode):
            modes.append(path)
    return changed, modes


def main(argv: list[str] | None = None) -> int:
    """`python3 policy.py` inside the countersign workflow, in a checkout with full history. The base
    and head commits come from the event; everything trusted is read from the base."""
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        pr = event["pull_request"]
        repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
        base, head = pr["base"]["sha"], pr["head"]["sha"]
        # Bots are accepted by the base branch as it is now; drift is measured from where the PR
        # branched off, so updates merged into the base since then are not blamed on it.
        bots = accepted_bots_from(read_at(base)(POLICY_FILE))
        commits = [] if int(pr.get("commits", 0)) > MAX_COMMITS else fetch_commits(repo, int(pr["number"]), token)
        report = evaluate(pr, commits, bots, files_from_git, adr_patch_from_git)
        if not report.fatal:
            fork_point = _git("merge-base", base, head).strip()
            failures, notes = check_drift(read_at(fork_point), read_at(head), *changes_between(fork_point, head))
            report.verdicts += failures
            report.notes += notes
    except (KeyError, OSError, ValueError, TypeError, AttributeError, RuntimeError, urllib.error.URLError) as exc:
        print(f"countersign policy: cannot run: {exc!r}", file=sys.stderr)
        return 2
    text = report.summary()
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(text)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
