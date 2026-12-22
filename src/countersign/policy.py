"""countersign CI policy check (design 0004, L3): runs on every pull request with a read-only token.

Rules:
  R1   every commit is Verified and attributable (classification below);
  R3   every commit is signed off (DCO) by its author;
  R4   the PR title is a Conventional Commit (it becomes the squash subject);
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
the local checkout, so a 250-commit PR costs at most 3 API calls. PRs with more than 250 commits fail
outright, because the commits endpoint silently truncates at 250.

Standard library only. Exit codes: 0 pass, 1 policy failure, 2 usage or environment error.
"""

from __future__ import annotations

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


@dataclass
class Report:
    title_ok: bool = True
    title_detail: str = ""
    verdicts: list[Verdict] = field(default_factory=list)
    fatal: str = ""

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


def accepted_bots_from(policy_text: str) -> set[str]:
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - CI runners have Python 3.11+
        sys.exit("countersign policy: Python 3.11+ is required")
    data = tomllib.loads(policy_text)
    bots = (data.get("agents") or {}).get("accepted_bots") or []
    return {b for b in bots if isinstance(b, str)}


def main(argv: list[str] | None = None) -> int:
    """`python3 tools/countersign/policy.py [--base-policy PATH]` inside the countersign workflow.
    The base branch's `.countersign.toml` must be given (the workflow extracts it from the base
    commit); the PR head's copy is never trusted."""
    args = sys.argv[1:] if argv is None else argv
    base_policy = args[args.index("--base-policy") + 1] if "--base-policy" in args else None
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        pr = event["pull_request"]
        repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
        bots = accepted_bots_from(Path(base_policy).read_text()) if base_policy and os.path.exists(base_policy) else set()
        commits = [] if int(pr.get("commits", 0)) > MAX_COMMITS else fetch_commits(repo, int(pr["number"]), token)
        report = evaluate(pr, commits, bots, files_from_git, adr_patch_from_git)
    except (KeyError, OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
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
