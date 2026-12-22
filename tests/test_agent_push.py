import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def _load_git_agent_push():
    """Import `countersign.git_agent_push`: the installed package when COUNTERSIGN_BIN_DIR is set
    (check.sh runs this suite with the installed tool's interpreter), else this checkout's src/."""
    if os.environ.get("COUNTERSIGN_BIN_DIR"):
        return importlib.import_module("countersign.git_agent_push")  # must be installed
    src = Path(__file__).resolve().parents[1] / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        return importlib.import_module("countersign.git_agent_push")
    except ImportError:
        return None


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
            gap.parse_github_owner_repo("https://github.com/Acme-Labs/widgets.git"),
            ("Acme-Labs", "widgets"),
        )
        self.assertEqual(
            gap.parse_github_owner_repo("git@github.com:acme/widgets.git"),
            ("acme", "widgets"),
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
                        "user.name=Alice Example",
                        "-c",
                        "user.email=1000002+alice@users.noreply.github.com",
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
                        "user.name=example-agent[bot]",
                        "-c",
                        "user.email=1000001+example-agent[bot]@users.noreply.github.com",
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
                        "user.name=Alice Example",
                        "-c",
                        "user.email=1000002+alice@users.noreply.github.com",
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


class RepoTestCase(unittest.TestCase):
    """A scratch repository as the working directory."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)], check=False))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        old = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, name: str, email: str, msg: str, cwd: Path | None = None) -> str:
        (Path(cwd or self.repo) / msg.replace(" ", "_")).write_text(msg)
        self.git("add", "-A", cwd=cwd)
        self.git("-c", f"user.name={name}", "-c", f"user.email={email}", "-c", "commit.gpgsign=false",
                 "commit", "-q", "-m", msg, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)


MY_BOT = ("example-agent[bot]", "1000001+example-agent[bot]@users.noreply.github.com")
OTHER_BOT = ("other-agent[bot]", "2000001+other-agent[bot]@users.noreply.github.com")


@unittest.skipIf(gap is None, "git-agent-push not importable")
class ExactAuthorshipTests(RepoTestCase):
    def test_only_the_resolved_bots_commits_are_published(self) -> None:
        base = self.commit("Alice", "alice@example.com", "base")
        mine = self.commit(*MY_BOT, "mine")
        self.assertEqual(gap.plan_unsigned_chain(base, mine, MY_BOT[1]), (base, [mine]))
        # Case-insensitive, like GitHub's email matching.
        self.assertEqual(gap.plan_unsigned_chain(base, mine, MY_BOT[1].upper())[1], [mine])
        theirs = self.commit(*OTHER_BOT, "theirs")
        with self.assertRaises(gap.AgentPushError) as ctx:
            gap.plan_unsigned_chain(base, theirs, MY_BOT[1])
        self.assertIn("other-agent[bot]", str(ctx.exception))
        # The legacy identity (no resolved email) keeps accepting any bot author.
        self.assertEqual(gap.plan_unsigned_chain(base, theirs)[1], [mine, theirs])


@unittest.skipIf(gap is None, "git-agent-push not importable")
class BaseRefTests(RepoTestCase):
    """`--base` in fork clones: the push remote's branch, or `upstream`'s when it is ahead."""

    def setUp(self) -> None:
        super().setUp()
        self.commit("Alice", "alice@example.com", "base")
        self.upstream = self.tmp / "upstream.git"
        self.fork = self.tmp / "fork.git"
        self.git("clone", "-q", "--bare", str(self.repo), str(self.upstream))
        self.git("clone", "-q", "--bare", str(self.repo), str(self.fork))
        self.git("remote", "add", "origin", str(self.fork))
        self.git("remote", "add", "upstream", str(self.upstream))

    def advance_upstream(self) -> None:
        work = self.tmp / "work"
        self.git("clone", "-q", str(self.upstream), str(work))
        self.commit("Alice", "alice@example.com", "upstream moved", cwd=work)
        self.git("push", "-q", "origin", "main", cwd=work)

    def test_push_remote_branch_when_current(self) -> None:
        self.assertEqual(gap.resolve_base_ref("origin", "main"), "origin/main")

    def test_upstream_when_the_fork_is_behind(self) -> None:
        self.advance_upstream()
        self.assertEqual(gap.resolve_base_ref("origin", "main"), "upstream/main")

    def test_upstream_when_the_fork_lacks_the_branch(self) -> None:
        self.git("--git-dir", str(self.upstream), "branch", "release", "main")
        self.assertEqual(gap.resolve_base_ref("origin", "release"), "upstream/release")

    def test_explicit_remote_and_missing_refs(self) -> None:
        self.advance_upstream()
        self.assertEqual(gap.resolve_base_ref("origin", "origin/main"), "origin/main")
        self.assertEqual(gap.resolve_base_ref("origin", "upstream/main"), "upstream/main")
        with self.assertRaises(gap.AgentPushError):
            gap.resolve_base_ref("origin", "no-such-branch")


@unittest.skipIf(gap is None, "git-agent-push not importable")
class TokenSourceTests(unittest.TestCase):
    def test_resolved_identity_uses_countersign_tokens_and_ignores_the_environment(self) -> None:
        from unittest import mock

        from countersign import config, github
        from countersign.git_agent import BotIdentity
        from countersign.identity import Target

        agent = config.parse_config({"version": 1, "agent": [{
            "name": "example", "app_owner": "acme", "app_id": 1, "app_slug": "example-agent",
            "bot_user_id": 1000001, "scopes": ["acme/*"]}]}).agents[0]
        bot = BotIdentity(agent.git_name, agent.git_email, Target("acme", "widgets"), agent)
        with mock.patch.dict(os.environ, {"GH_TOKEN": "ghs_from_env"}), \
                mock.patch.object(github, "get_token", return_value=github.Token("ghs_resolved", 0)) as get:
            self.assertEqual(gap.get_app_token(bot), "ghs_resolved")
        self.assertEqual(get.call_args.args[2], Target("acme", "widgets"))
        with mock.patch.object(github, "get_token", side_effect=github.NotInstalled("not installed")):
            with self.assertRaises(gap.AgentPushError):
                gap.get_app_token(bot)

    def test_legacy_identity_keeps_the_environment_token(self) -> None:
        from unittest import mock

        from countersign.git_agent import BotIdentity

        with mock.patch.dict(os.environ, {"GH_TOKEN": "ghs_from_env"}):
            self.assertEqual(gap.get_app_token(BotIdentity("x[bot]", "1+x[bot]@e", None, None)), "ghs_from_env")


if __name__ == "__main__":
    unittest.main()
