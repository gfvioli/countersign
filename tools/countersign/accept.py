#!/usr/bin/env python3
"""Mark proposed ADRs and ADR amendments as accepted (run by adr-accept.yml).

Supports the 3-tier ADR lifecycle:
1. New Proposed ADR (`- **Status:** Proposed` -> `- **Status:** Accepted (DATE, NAME; #N)`).
2. Superseding ADR (`- **Supersedes:** MMMM` updates `MMMM` + `docs/adr/README.md`).
3. Append-only Amendment (`## Amendment (YYYY-MM-DD, Proposed)` -> `## Amendment (DATE, NAME; #N)`).
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import re
import sys
from pathlib import Path

STATUS_PROPOSED = re.compile(r"^- \*\*Status:\*\* Proposed\b.*$", re.MULTILINE)
STATUS_ANY = re.compile(r"^- \*\*Status:\*\* .*$", re.MULTILINE)
SUPERSEDES_LINE = re.compile(r"^- \*\*Supersedes:\*\* (.*)$", re.MULTILINE)
AMENDMENT_PROPOSED = re.compile(
    r"^## Amendment \((?:(\d{4}-\d{2}-\d{2}),\s*)?Proposed\)(.*)$",
    re.MULTILINE,
)
ADR_NAME = re.compile(r"^(?!0000)(\d{4})-[a-z0-9-]+\.md$")
ADR_NUM_REF = re.compile(r"\b(\d{4})\b")


def accept_adr(text: str, approver: str, pr: int, date: str) -> str | None:
    updated = text
    changed = False

    if STATUS_PROPOSED.search(updated):
        updated = STATUS_PROPOSED.sub(
            f"- **Status:** Accepted ({date}, {approver}; #{pr})",
            updated,
            count=1,
        )
        changed = True

    def _replace_amendment(m: re.Match[str]) -> str:
        amend_date = m.group(1) or date
        rest = m.group(2)
        return f"## Amendment ({amend_date}, {approver}; #{pr}){rest}"

    new_updated, n_amends = AMENDMENT_PROPOSED.subn(_replace_amendment, updated)
    if n_amends > 0:
        updated = new_updated
        changed = True

    return updated if changed else None


def superseded_numbers(text: str) -> list[str]:
    m = SUPERSEDES_LINE.search(text)
    if not m:
        return []
    seen: list[str] = []
    for num in ADR_NUM_REF.findall(m.group(1)):
        if num not in seen:
            seen.append(num)
    return seen


def mark_superseded_adr(
    text: str, by_num: str, by_filename: str, approver: str, pr: int, date: str
) -> str | None:
    target = f"- **Status:** Superseded by [{by_num}]({by_filename}) ({date}, {approver}; #{pr})"
    if not STATUS_ANY.search(text):
        return None
    new_text = STATUS_ANY.sub(target, text, count=1)
    return new_text if new_text != text else None


def accept_index(text: str, number: str) -> str:
    row = re.compile(rf"^(\| \[{number}\]\([^)]*\) \|.*\| )Proposed( \|)$", re.MULTILINE)
    return row.sub(r"\1Accepted\2", text, count=1)


def supersede_index(text: str, old_number: str, by_num: str, by_filename: str) -> str:
    row = re.compile(
        rf"^(\| \[{old_number}\]\([^)]*\) \| [^|]+ \| )[^|]+?( \|)$",
        re.MULTILINE,
    )
    return row.sub(rf"\1Superseded by [{by_num}]({by_filename})\2", text, count=1)


CREATE_COMMIT_MUTATION = (
    "mutation($input: CreateCommitOnBranchInput!) { "
    "createCommitOnBranch(input: $input) { commit { oid } } }"
)


def build_graphql_commit_request(
    *,
    repo: str,
    branch: str,
    head_oid: str,
    headline: str,
    body_lines: list[str],
    signoff: str,
    repo_root: Path,
    files: list[str],
) -> dict[str, object]:
    additions = []
    for f in files:
        p = Path(f).resolve()
        rel = p.relative_to(repo_root.resolve()).as_posix()
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        additions.append({"path": rel, "contents": b64})
    body_parts = ["\n".join(body_lines).strip(), f"Signed-off-by: {signoff}"]
    body = "\n\n".join(part for part in body_parts if part)
    return {
        "query": CREATE_COMMIT_MUTATION,
        "variables": {
            "input": {
                "branch": {
                    "repositoryNameWithOwner": repo,
                    "branchName": branch,
                },
                "message": {
                    "headline": headline,
                    "body": body,
                },
                "fileChanges": {
                    "additions": additions,
                },
                "expectedHeadOid": head_oid,
            }
        },
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--approver", required=True)
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--graphql-input", help="Write createCommitOnBranch variables JSON here")
    ap.add_argument("--repo", help="owner/name for --graphql-input")
    ap.add_argument("--branch", help="branch name for --graphql-input")
    ap.add_argument("--head-oid", help="expectedHeadOid for --graphql-input")
    ap.add_argument(
        "--signoff",
        default="github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>",
    )
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("files", nargs="*")
    a = ap.parse_args(argv)

    changed: list[str] = []

    def record(path: Path) -> None:
        s = str(path)
        if s not in changed:
            changed.append(s)

    for f in a.files:
        p = Path(f)
        m = ADR_NAME.match(p.name)
        if not m or p.parent.name != "adr" or not p.exists():
            continue
        before_adr = p.read_text(encoding="utf-8")
        was_proposed = bool(STATUS_PROPOSED.search(before_adr))
        new = accept_adr(before_adr, a.approver, a.pr, a.date)
        if new is None:
            continue
        p.write_text(new, encoding="utf-8")
        record(p)

        adr_dir = p.parent
        number = m.group(1)
        index = adr_dir / "README.md"
        index_text = index.read_text(encoding="utf-8") if index.exists() else None
        new_index = index_text

        if new_index is not None and was_proposed:
            new_index = accept_index(new_index, number)

        if was_proposed:
            for old_num in superseded_numbers(new):
                if old_num == number:
                    continue
                for old_path in sorted(adr_dir.glob(f"{old_num}-*.md")):
                    if not ADR_NAME.match(old_path.name):
                        continue
                    sup = mark_superseded_adr(
                        old_path.read_text(encoding="utf-8"),
                        number,
                        p.name,
                        a.approver,
                        a.pr,
                        a.date,
                    )
                    if sup is not None:
                        old_path.write_text(sup, encoding="utf-8")
                        record(old_path)
                    if new_index is not None:
                        new_index = supersede_index(new_index, old_num, number, p.name)

        if index.exists() and new_index is not None and new_index != index_text:
            index.write_text(new_index, encoding="utf-8")
            record(index)

    if a.graphql_input and changed:
        if not (a.repo and a.branch and a.head_oid):
            ap.error("--graphql-input requires --repo, --branch, and --head-oid")
        payload = build_graphql_commit_request(
            repo=a.repo,
            branch=a.branch,
            head_oid=a.head_oid,
            headline=f"docs(adr): accepted on approval by {a.approver} (#{a.pr})",
            body_lines=changed,
            signoff=a.signoff,
            repo_root=Path(a.repo_root),
            files=changed,
        )
        Path(a.graphql_input).write_text(json.dumps(payload), encoding="utf-8")

    for c in changed:
        print(c)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
