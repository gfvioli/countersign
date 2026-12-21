import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


def _load_git_agent_push():
    candidates = [
        Path(__file__).resolve().parents[2] / "scripts" / "git-agent-push",
        Path(shutil.which("git-agent-push") or ""),
        Path.home() / ".local" / "bin" / "git-agent-push",
    ]
    script = next((p for p in candidates if p.is_file()), None)
    if script is None:
        return None
    loader = importlib.machinery.SourceFileLoader("git_agent_push", str(script))
    spec = importlib.util.spec_from_loader("git_agent_push", loader)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gap = _load_git_agent_push()


class FakeGitHubClient:
    """In-memory mock of GitHub's Git Database API backed by `git mktree`/`hash-object`."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self.blobs: set[str] = set()

    def create_blob(self, content: bytes) -> str:
        res = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=self.repo_dir,
            input=content,
            check=True,
            capture_output=True,
        )
        sha = res.stdout.decode().strip()
        self.blobs.add(sha)
        return sha

    def create_tree(self, base_tree: str | None, entries: list[dict]) -> str:
        # Simulate GitHub's `POST /git/trees` with `base_tree` using a scratch index.
        idx = self.repo_dir / ".git" / "fake_gh_index"
        env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
        if idx.exists():
            idx.unlink()
        if base_tree:
            subprocess.run(
                ["git", "read-tree", base_tree],
                cwd=self.repo_dir,
                env=env,
                check=True,
            )
        for e in entries:
            if e["sha"] is None:
                subprocess.run(
                    ["git", "update-index", "--force-remove", e["path"]],
                    cwd=self.repo_dir,
                    env=env,
                    check=True,
                )
            else:
                subprocess.run(
                    ["git", "update-index", "--add", "--cacheinfo", f"{e['mode']},{e['sha']},{e['path']}"],
                    cwd=self.repo_dir,
                    env=env,
                    check=True,
                )
        res = subprocess.run(
            ["git", "write-tree"],
            cwd=self.repo_dir,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        if idx.exists():
            idx.unlink()
        return res.stdout.strip()


@unittest.skipIf(gap is None, "git-agent-push not installed on this runner")
class GitAgentPushTests(unittest.TestCase):
    def test_parses_https_and_ssh_github_remotes(self) -> None:
        self.assertEqual(
            gap.parse_github_owner_repo("https://github.com/guarapiche-labs/ledge-rs.git"),
            ("guarapiche-labs", "ledge-rs"),
        )
        self.assertEqual(
            gap.parse_github_owner_repo("git@github.com:gfvioli/repo-skeleton.git"),
            ("gfvioli", "repo-skeleton"),
        )

    def test_builds_exact_merkle_tree_with_exec_modes_and_deletions_and_rejects_human_commits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            old_cwd = Path.cwd()
            try:
                os.chdir(repo)
                subprocess.run(["git", "init", "-b", "main"], check=True, capture_output=True)
                (repo / "old.txt").write_text("remove me\n")
                (repo / "keep.txt").write_text("v1\n")
                subprocess.run(["git", "add", "-A"], check=True)
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=Gian Violi",
                        "-c",
                        "user.email=96206151+gfvioli@users.noreply.github.com",
                        "-c",
                        "commit.gpgsign=false",
                        "commit",
                        "-m",
                        "chore: base",
                    ],
                    check=True,
                    capture_output=True,
                )
                base_sha = gap.git("rev-parse", "HEAD")

                # Feature branch with a bot commit modifying keep.txt, deleting old.txt,
                # and adding an executable 100755 script.
                subprocess.run(["git", "checkout", "-b", "feat/test"], check=True, capture_output=True)
                (repo / "old.txt").unlink()
                (repo / "keep.txt").write_text("v2\n")
                (repo / "scripts").mkdir()
                run_sh = repo / "scripts" / "run.sh"
                run_sh.write_text("#!/bin/sh\necho hi\n")
                run_sh.chmod(0o755)
                subprocess.run(["git", "add", "-A"], check=True)
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=gfvioli-piagent[bot]",
                        "-c",
                        "user.email=370413297+gfvioli-piagent[bot]@users.noreply.github.com",
                        "-c",
                        "commit.gpgsign=false",
                        "commit",
                        "-m",
                        "feat: bot change",
                    ],
                    check=True,
                    capture_output=True,
                )
                bot_sha = gap.git("rev-parse", "HEAD")

                anchor, unsigned = gap.plan_unsigned_chain(base_sha, bot_sha)
                self.assertEqual(anchor, base_sha)
                self.assertEqual(unsigned, [bot_sha])

                fake_gh = FakeGitHubClient(repo)
                uploaded: dict[str, str] = {}
                gh_tree = gap.build_remote_tree_for_commit(
                    fake_gh,  # type: ignore[arg-type]
                    local_parent=base_sha,
                    local_commit=bot_sha,
                    remote_parent_tree=gap.commit_tree(base_sha),
                    uploaded_blobs=uploaded,
                )
                self.assertEqual(gh_tree, gap.commit_tree(bot_sha))

                # Adding a non-bot (human) unsigned commit on top must be rejected by plan_unsigned_chain.
                (repo / "human.txt").write_text("oops\n")
                subprocess.run(["git", "add", "human.txt"], check=True)
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=Gian Violi",
                        "-c",
                        "user.email=96206151+gfvioli@users.noreply.github.com",
                        "-c",
                        "commit.gpgsign=false",
                        "commit",
                        "-m",
                        "feat: human unsigned",
                    ],
                    check=True,
                    capture_output=True,
                )
                human_head = gap.git("rev-parse", "HEAD")
                with self.assertRaises(gap.AgentPushError):
                    gap.plan_unsigned_chain(base_sha, human_head)
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
