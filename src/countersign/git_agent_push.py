"""Push agent branch commits to GitHub as GitHub-App-signed ('Verified') commits.

Why this exists:
  GitHub Apps (`gfvioli-piagent[bot]`) cannot upload SSH signing keys, and agents must NEVER
  use the human maintainer's SSH signing key. However, when a GitHub App creates commits via
  GitHub's Git Database REST API (`POST /repos/{owner}/{repo}/git/commits`) with `author` and
  `committer` omitted, GitHub cryptographically signs every commit on behalf of the App
  (`gfvioli-piagent[bot]`) and marks it `Verified` on GitHub—with zero human passphrase prompts
  and zero extra GitHub Enterprise seats.

How it works:
  1. Refuses `main` / `master` (feature branches only).
  2. Finds trailing unsigned `[bot]` commits on `HEAD` above the remote base (`origin/<branch>`
     or `origin/main`). Already-signed parent commits are preserved untouched.
  3. Uploads only changed blobs + builds the new Git tree on GitHub via `base_tree`, preserving
     exact modes (`100644`, `100755`, `120000`) and file deletions, and asserts Merkle equality:
     `github_tree_sha == local_tree_sha`.
  4. Mints signed commits via `POST /repos/{owner}/{repo}/git/commits` (no `author`/`committer`).
  5. Updates `refs/heads/<branch>` ONCE on GitHub (so CI runs once), fetches `<branch>`, and
     atomically advances local `HEAD` via `git update-ref` without touching working-tree files.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PROTECTED_BRANCHES = {"main", "master"}
GITHUB_REMOTE_RE = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+)/([^/\s]+?)(?:\.git)?$"
)


class AgentPushError(RuntimeError):
    pass


def git(*args: str, binary: bool = False) -> str | bytes:
    res = subprocess.run(
        ["git", *args],
        check=False,
        capture_output=True,
    )
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise AgentPushError(f"git {' '.join(args)} failed: {err}")
    return res.stdout if binary else res.stdout.decode("utf-8").strip()


def try_git(*args: str) -> str | None:
    res = subprocess.run(["git", *args], check=False, capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else None


def parse_github_owner_repo(remote_url: str) -> tuple[str, str]:
    m = GITHUB_REMOTE_RE.match(remote_url.strip())
    if not m:
        raise AgentPushError(f"Remote URL is not a recognized GitHub repository: {remote_url}")
    return m.group(1), m.group(2)


def commit_has_signature(sha: str) -> bool:
    raw = git("cat-file", "commit", sha)
    assert isinstance(raw, str)
    header, _, _ = raw.partition("\n\n")
    return any(line.startswith("gpgsig ") for line in header.splitlines())


def commit_parents(sha: str) -> list[str]:
    line = git("rev-list", "--parents", "-n", "1", sha)
    assert isinstance(line, str)
    parts = line.split()
    return parts[1:]


def commit_tree(sha: str) -> str:
    out = git("rev-parse", f"{sha}^{{tree}}")
    assert isinstance(out, str)
    return out


def commit_author_email(sha: str) -> str:
    out = git("log", "-n", "1", "--format=%ae", sha)
    assert isinstance(out, str)
    return out


def commit_message(sha: str) -> str:
    res = subprocess.run(
        ["git", "log", "-n", "1", "--format=%B", sha],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.rstrip("\n")


def diff_tree_entries(parent_sha: str, child_sha: str) -> list[tuple[str, str, str, str]]:
    """Return `(old_mode, new_mode, new_blob_sha, "status:path")` for changes from parent -> child."""
    raw = git(
        "diff-tree",
        "-r",
        "-z",
        "--no-commit-id",
        "--no-renames",
        parent_sha,
        child_sha,
        binary=True,
    )
    assert isinstance(raw, bytes)
    if not raw:
        return []
    parts = raw.rstrip(b"\x00").split(b"\x00")
    out: list[tuple[str, str, str, str]] = []
    i = 0
    while i < len(parts):
        meta = parts[i].decode("utf-8")
        path = parts[i + 1].decode("utf-8")
        i += 2
        # meta format: ":<old_mode> <new_mode> <old_sha> <new_sha> <status>"
        fields = meta.lstrip(":").split(" ")
        old_mode, new_mode, _old_sha, new_sha, status = fields[:5]
        out.append((old_mode, new_mode, new_sha, f"{status}:{path}"))
    return out


def get_app_token() -> str:
    env_tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if env_tok:
        return env_tok.strip()
    helper = Path.home() / ".local" / "bin" / "gh-app-token"
    if not helper.is_file():
        raise AgentPushError(f"GitHub App token helper not found at {helper}")
    res = subprocess.run([str(helper)], check=False, capture_output=True, text=True)
    if res.returncode != 0 or not res.stdout.strip():
        raise AgentPushError("gh-app-token failed to mint an installation token")
    return res.stdout.strip()


class GitHubGitClient:
    def __init__(self, owner: str, repo: str, token: str) -> None:
        self.base = f"https://api.github.com/repos/{owner}/{repo}"
        self.token = token

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        url = f"{self.base}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "git-agent-push",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 404:
                return 404, {}
            raise AgentPushError(f"GitHub API {method} {path} -> HTTP {exc.code}: {err_body}") from exc

    def get_branch_oid(self, branch: str) -> str | None:
        quoted = urllib.parse.quote(branch, safe="/")
        code, data = self.request("GET", f"/git/ref/heads/{quoted}")
        if code == 404:
            return None
        return data["object"]["sha"]

    def commit_exists(self, sha: str) -> bool:
        code, _ = self.request("GET", f"/git/commits/{sha}")
        return code == 200

    def create_blob(self, content: bytes) -> str:
        b64 = base64.b64encode(content).decode("ascii")
        _, data = self.request("POST", "/git/blobs", {"content": b64, "encoding": "base64"})
        return data["sha"]

    def create_tree(self, base_tree: str | None, entries: list[dict]) -> str:
        payload: dict[str, object] = {"tree": entries}
        if base_tree is not None:
            payload["base_tree"] = base_tree
        _, data = self.request("POST", "/git/trees", payload)
        return data["sha"]

    def create_signed_bot_commit(self, message: str, tree_sha: str, parents: list[str]) -> str:
        # Omitting `author` and `committer` instructs GitHub to attribute and cryptographically
        # sign the commit as the authenticated GitHub App (`gfvioli-piagent[bot]`).
        _, data = self.request(
            "POST",
            "/git/commits",
            {"message": message, "tree": tree_sha, "parents": parents},
        )
        return data["sha"]

    def update_or_create_branch(self, branch: str, sha: str, *, exists: bool, force: bool) -> None:
        if not exists:
            self.request("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
        else:
            quoted = urllib.parse.quote(branch, safe="/")
            self.request("PATCH", f"/git/refs/heads/{quoted}", {"sha": sha, "force": force})


def plan_unsigned_chain(base_ref: str, head_sha: str) -> tuple[str, list[str]]:
    """Return `(anchor_parent_sha, [unsigned_commits_oldest_to_newest])`."""
    rev_range = f"{base_ref}..{head_sha}"
    out = git("rev-list", "--reverse", rev_range)
    assert isinstance(out, str)
    commits = [c for c in out.splitlines() if c]
    if not commits:
        return head_sha, []

    first_unsigned_idx: int | None = None
    for idx, c in enumerate(commits):
        parents = commit_parents(c)
        if len(parents) != 1:
            raise AgentPushError(f"Merge or root commit {c[:8]} in branch range is not supported; rebase linearly onto main.")
        if not commit_has_signature(c):
            first_unsigned_idx = idx
            break

    if first_unsigned_idx is None:
        return head_sha, []

    unsigned = commits[first_unsigned_idx:]
    anchor = commit_parents(unsigned[0])[0]
    for c in unsigned:
        ae = commit_author_email(c)
        if "[bot]@" not in ae:
            raise AgentPushError(
                f"Refusing to re-sign non-bot commit {c[:8]} (author {ae}) as bot. "
                "Agents must commit with `git agent-commit`."
            )
    return anchor, unsigned


def build_remote_tree_for_commit(
    gh: GitHubGitClient,
    local_parent: str,
    local_commit: str,
    remote_parent_tree: str,
    uploaded_blobs: dict[str, str],
) -> str:
    expected_tree = commit_tree(local_commit)
    if expected_tree == remote_parent_tree:
        return remote_parent_tree

    changes = diff_tree_entries(local_parent, local_commit)
    tree_entries: list[dict] = []
    for old_mode, new_mode, new_blob_sha, status_and_path in changes:
        status, _, path = status_and_path.partition(":")
        if status.startswith("D"):
            mode = old_mode if old_mode in {"100644", "100755", "120000"} else "100644"
            tree_entries.append({"path": path, "mode": mode, "type": "blob", "sha": None})
        else:
            if new_mode == "160000":
                raise AgentPushError(f"Submodule entry {path} is not supported by git-agent-push")
            if new_blob_sha not in uploaded_blobs:
                raw_blob = git("cat-file", "blob", new_blob_sha, binary=True)
                assert isinstance(raw_blob, bytes)
                gh_blob = gh.create_blob(raw_blob)
                if gh_blob != new_blob_sha:
                    raise AgentPushError(
                        f"Blob SHA mismatch for {path}: local {new_blob_sha} != GitHub {gh_blob}"
                    )
                uploaded_blobs[new_blob_sha] = gh_blob
            tree_entries.append(
                {"path": path, "mode": new_mode, "type": "blob", "sha": new_blob_sha}
            )

    gh_tree = gh.create_tree(remote_parent_tree, tree_entries)
    if gh_tree != expected_tree:
        raise AgentPushError(
            f"Merkle tree mismatch for {local_commit[:8]}: local {expected_tree} != GitHub {gh_tree}"
        )
    return gh_tree


def run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="Push feature-branch bot commits and sign them on GitHub as gfvioli-piagent[bot]."
    )
    ap.add_argument("remote", nargs="?", default="origin", help="Git remote (default: origin)")
    ap.add_argument("branch", nargs="?", help="Branch name (default: current checked-out branch)")
    ap.add_argument("--base", default="main", help="Base branch on remote (default: main)")
    ap.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Force-update remote feature branch (still forbidden on main/master)",
    )
    ap.add_argument(
        "--force-with-lease",
        action="store_true",
        help="Force-update only if remote branch still matches local tracking ref",
    )
    a = ap.parse_args(argv)

    cur_branch = try_git("symbolic-ref", "--quiet", "--short", "HEAD")
    if not cur_branch:
        raise AgentPushError("HEAD is detached; switch to a feature branch before running git agent-push.")
    branch = a.branch or cur_branch
    if branch != cur_branch:
        raise AgentPushError(f"Checkout '{branch}' first (currently on '{cur_branch}').")
    if branch in PROTECTED_BRANCHES:
        raise AgentPushError(f"Refusing to push to protected branch '{branch}' (open a PR from a feature branch).")

    remote_url = git("remote", "get-url", a.remote)
    assert isinstance(remote_url, str)
    owner, repo = parse_github_owner_repo(remote_url)
    head_sha = git("rev-parse", "HEAD")
    assert isinstance(head_sha, str)

    # Refresh base ref quietly so anchor detection is current.
    subprocess.run(["git", "fetch", "--quiet", a.remote, a.base], check=False)
    base_ref = f"{a.remote}/{a.base}"
    if not try_git("rev-parse", "--verify", base_ref):
        raise AgentPushError(f"Base ref '{base_ref}' not found; fetch {a.remote} first.")

    token = get_app_token()
    gh = GitHubGitClient(owner, repo, token)

    remote_branch_oid = gh.get_branch_oid(branch)
    if a.force_with_lease and remote_branch_oid is not None:
        expected_tracking = try_git("rev-parse", "--verify", f"refs/remotes/{a.remote}/{branch}")
        if expected_tracking and expected_tracking != remote_branch_oid:
            raise AgentPushError(
                f"--force-with-lease rejected: {a.remote}/{branch} on GitHub is {remote_branch_oid[:8]}, "
                f"expected {expected_tracking[:8]}. Fetch and rebase first."
            )

    anchor_sha, unsigned = plan_unsigned_chain(base_ref, head_sha)

    if not unsigned:
        if remote_branch_oid == head_sha:
            print(f"Everything up-to-date on {a.remote}/{branch} ({head_sha[:8]}, already signed).")
            return 0
        if not gh.commit_exists(head_sha):
            raise AgentPushError(
                f"HEAD {head_sha[:8]} is locally signed (not GitHub-signed) and missing on GitHub."
            )
        gh.update_or_create_branch(
            branch,
            head_sha,
            exists=remote_branch_oid is not None,
            force=a.force or a.force_with_lease,
        )
        git("fetch", "--quiet", a.remote, branch)
        git("branch", f"--set-upstream-to={a.remote}/{branch}", branch)
        print(f"Updated {a.remote}/{branch} -> {head_sha[:8]}.")
        return 0

    if not gh.commit_exists(anchor_sha):
        raise AgentPushError(
            f"Parent commit {anchor_sha[:8]} does not exist on GitHub yet; ensure your branch is based on {base_ref}."
        )

    if (
        remote_branch_oid is not None
        and remote_branch_oid != anchor_sha
        and not (a.force or a.force_with_lease)
    ):
        raise AgentPushError(
            f"Non-fast-forward update on {a.remote}/{branch} (remote at {remote_branch_oid[:8]}, "
            f"local unsigned chain starts at {anchor_sha[:8]}). Pass --force-with-lease after rebasing."
        )

    uploaded_blobs: dict[str, str] = {}
    remote_parent_sha = anchor_sha
    remote_parent_tree = commit_tree(anchor_sha)
    local_parent_sha = anchor_sha

    for c in unsigned:
        new_tree = build_remote_tree_for_commit(
            gh,
            local_parent=local_parent_sha,
            local_commit=c,
            remote_parent_tree=remote_parent_tree,
            uploaded_blobs=uploaded_blobs,
        )
        msg = commit_message(c)
        signed_sha = gh.create_signed_bot_commit(msg, new_tree, [remote_parent_sha])
        print(f"  signed {c[:8]} -> {signed_sha[:8]} ({msg.splitlines()[0]})")
        remote_parent_sha = signed_sha
        remote_parent_tree = new_tree
        local_parent_sha = c

    final_sha = remote_parent_sha
    gh.update_or_create_branch(
        branch,
        final_sha,
        exists=remote_branch_oid is not None,
        force=a.force or a.force_with_lease,
    )

    git("fetch", "--quiet", a.remote, branch)
    branch_ref = f"refs/heads/{branch}"
    git("update-ref", "-m", "git-agent-push: sync GitHub-signed bot commits", branch_ref, final_sha, head_sha)
    git("branch", f"--set-upstream-to={a.remote}/{branch}", branch)
    print(f"Pushed {len(unsigned)} GitHub-Verified bot commit(s) to {a.remote}/{branch} ({final_sha[:8]}).")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return run(sys.argv[1:] if argv is None else argv)
    except AgentPushError as exc:
        print(f"git-agent-push: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
