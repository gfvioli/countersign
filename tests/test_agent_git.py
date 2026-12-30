"""End-to-end tests for `git agent` against real git, in a repo configured to sign like a human's.

The repo enables commit/tag signing with an SSH "signing program" that records every invocation,
so a test fails if any agent operation even *attempts* to sign with the human's key.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

# Commands under test: the packaged entry points. check.sh installs the package into a scratch tool
# directory and runs this suite with COUNTERSIGN_BIN_DIR pointing at it; plain runs skip it.
_BIN = os.environ.get("COUNTERSIGN_BIN_DIR", "")
_SCRIPTS = Path(_BIN)
BOT_EMAIL = "1000001+example-agent[bot]@users.noreply.github.com"
HUMAN_EMAIL = "human@example.com"


@unittest.skipUnless(shutil.which("git"), "git not installed")
@unittest.skipUnless(_BIN, "needs the installed commands (COUNTERSIGN_BIN_DIR, set by scripts/check.sh)")
class GitAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.sign_log = self.tmp / "sign-attempts.log"
        signer = self.tmp / "fake-ssh-keygen"
        signer.write_text(f'#!/bin/sh\necho "$@" >> "{self.sign_log}"\nexit 1\n')
        signer.chmod(0o755)
        home = self.tmp / "home"
        home.mkdir()
        self.env = {
            "PATH": f"{_SCRIPTS}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "SSH_AUTH_SOCK": "/nonexistent/agent.sock",
            "GIT_AUTHOR_NAME": "Env Override",  # must not leak into agent commits
            "AGENT_GIT_NAME": "someone-else[bot]",  # ignored: identity comes from the resolver only
        }
        # The countersign identity: example-agent[bot] for every acme/* repository.
        self.config = home / ".config" / "countersign" / "config.toml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(
            'version = 1\n[[agent]]\nname = "example"\napp_owner = "acme"\napp_id = 1\n'
            'app_slug = "example-agent"\nbot_user_id = 1000001\nscopes = ["acme/*"]\n'
        )
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", "git@github.com:acme/widgets.git")
        for key, val in (
            ("user.name", "Human"),
            ("user.email", HUMAN_EMAIL),
            ("user.signingkey", str(self.tmp / "human_key.pub")),
            ("gpg.format", "ssh"),
            ("gpg.ssh.program", str(signer)),
            ("commit.gpgsign", "true"),
            ("tag.gpgsign", "true"),
            ("pull.rebase", "true"),
        ):
            self.git("config", key, val)

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=check, capture_output=True, text=True
        )

    def human_commit(self, name: str) -> None:
        """A pre-existing human commit; signing is skipped here only to build fixtures."""
        (self.repo / name).write_text(name)
        self.git("add", name)
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-s", "-m", f"feat: {name}")

    def agent(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.git("agent", *args, check=check)

    def agent_commit(self, name: str) -> None:
        (self.repo / name).write_text(name)
        self.git("add", name)
        self.agent("commit", "-q", "-m", f"feat: {name}")

    def fmt(self, rev: str, f: str) -> str:
        return self.git("log", "-n", "1", f"--format={f}", rev).stdout.strip()

    def assert_bot_unsigned(self, rev: str, *, author_bot: bool = True) -> None:
        self.assertEqual(self.fmt(rev, "%ce"), BOT_EMAIL, rev)
        if author_bot:
            self.assertEqual(self.fmt(rev, "%ae"), BOT_EMAIL, rev)
        raw = self.git("cat-file", "commit", rev).stdout
        self.assertNotIn("\ngpgsig ", raw.partition("\n\n")[0], rev)

    def assert_no_sign_attempts(self) -> None:
        attempts = self.sign_log.read_text() if self.sign_log.exists() else ""
        self.assertEqual(attempts, "", "an agent operation tried to sign with the human key")

    def test_commit_is_bot_unsigned_and_signed_off(self) -> None:
        self.human_commit("a")
        self.agent_commit("b")
        self.assert_bot_unsigned("HEAD")
        self.assertNotEqual(self.fmt("HEAD", "%an"), "Env Override")
        self.assertIn(f"Signed-off-by: example-agent[bot] <{BOT_EMAIL}>", self.fmt("HEAD", "%B"))
        self.assertEqual(self.git("agent-commit", "--allow-empty", "-q", "-m", "chore: x").returncode, 0)
        self.assert_bot_unsigned("HEAD")
        self.assert_no_sign_attempts()

    def test_commit_refuses_protected_paths(self) -> None:
        (self.repo / ".countersign.toml").write_text(
            'countersign = "0.1.0"\n[project]\nname = "widgets"\nmaintainers = ["alice"]\n'
            '[guard]\nlocked_paths = ["LOCKED.md"]\n'
        )
        self.git("add", ".countersign.toml")
        self.human_commit("base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        before = self.fmt("HEAD", "%H")
        (self.repo / "LOCKED.md").write_text("x")
        self.git("add", "LOCKED.md")
        res = self.agent("commit", "-m", "feat: x", check=False)
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertIn("LOCKED.md [no-locked-path-change]", res.stderr)
        self.assertEqual(self.fmt("HEAD", "%H"), before)

    def test_rebase_rewrites_committer_to_bot_without_signing(self) -> None:
        self.human_commit("base")
        self.git("checkout", "-q", "-b", "feat")
        self.agent_commit("f1")
        self.agent_commit("f2")
        self.git("checkout", "-q", "main")
        self.human_commit("main2")
        self.git("checkout", "-q", "feat")
        self.agent("rebase", "-q", "main")
        self.assertEqual(self.fmt("HEAD~2", "%s"), "feat: main2")
        self.assert_bot_unsigned("HEAD")
        self.assert_bot_unsigned("HEAD~1")
        self.assert_no_sign_attempts()

    def test_rebase_conflict_continue_and_abort(self) -> None:
        self.human_commit("base")
        self.git("checkout", "-q", "-b", "feat")
        (self.repo / "base").write_text("feature side")
        self.git("add", "base")
        self.agent("commit", "-q", "-m", "fix: feature side")
        self.git("checkout", "-q", "main")
        (self.repo / "base").write_text("main side")
        self.git("add", "base")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-s", "-m", "fix: main side")
        self.git("checkout", "-q", "feat")

        self.assertNotEqual(self.agent("rebase", "main", check=False).returncode, 0)
        self.agent("rebase", "--abort")
        self.assertEqual(self.fmt("HEAD", "%s"), "fix: feature side")

        self.assertNotEqual(self.agent("rebase", "main", check=False).returncode, 0)
        (self.repo / "base").write_text("resolved")
        self.git("add", "base")
        self.git("-c", "core.editor=true", "agent", "rebase", "--continue")
        self.assert_bot_unsigned("HEAD")
        self.assertEqual(self.fmt("HEAD~1", "%s"), "fix: main side")
        self.assert_no_sign_attempts()

    def test_cherry_pick_and_revert(self) -> None:
        self.human_commit("base")
        self.git("checkout", "-q", "-b", "other")
        self.agent_commit("picked")
        picked = self.fmt("HEAD", "%H")
        self.git("checkout", "-q", "main")
        self.agent("cherry-pick", picked)
        self.assert_bot_unsigned("HEAD")
        self.agent("revert", "--no-edit", "HEAD")
        self.assert_bot_unsigned("HEAD")
        self.assertIn("Signed-off-by: example-agent[bot]", self.fmt("HEAD", "%B"))
        self.assertFalse((self.repo / "picked").exists())
        self.assert_no_sign_attempts()

    def test_cherry_pick_of_human_commit_keeps_human_author_but_bot_committer(self) -> None:
        self.human_commit("base")
        self.git("checkout", "-q", "-b", "other")
        self.human_commit("human-work")
        sha = self.fmt("HEAD", "%H")
        self.git("checkout", "-q", "main")
        self.agent("cherry-pick", sha)
        self.assertEqual(self.fmt("HEAD", "%ae"), HUMAN_EMAIL)
        self.assert_bot_unsigned("HEAD", author_bot=False)
        self.assert_no_sign_attempts()

    def test_merge_and_pull_rebase(self) -> None:
        self.human_commit("base")
        self.git("checkout", "-q", "-b", "side")
        self.agent_commit("s1")
        self.git("checkout", "-q", "main")
        # Feature branches stay linear: merge commits are refused before git runs.
        res = self.agent("merge", "--no-ff", "--no-edit", "side", check=False)
        self.assertEqual(res.returncode, 3)
        self.assertIn("linear", res.stderr)
        self.agent("merge", "--ff-only", "side")
        self.assertEqual(self.fmt("HEAD", "%s"), "feat: s1")
        self.agent_commit("m1")
        res = self.agent("pull", check=False)
        self.assertEqual(res.returncode, 3)

        upstream = self.tmp / "upstream.git"
        self.git("clone", "-q", "--bare", str(self.repo), str(upstream))
        # Fetch from the local bare repository; the push URL names the GitHub repository.
        self.git("remote", "set-url", "origin", str(upstream))
        self.git("remote", "set-url", "--push", "origin", "git@github.com:acme/widgets.git")
        self.git("fetch", "-q", "origin")
        self.git("branch", "-q", "--set-upstream-to=origin/main", "main")
        self.agent_commit("local")
        # Advance upstream behind our back so `pull` (pull.rebase=true) must rebase.
        other = self.tmp / "other"
        self.git("clone", "-q", str(upstream), str(other))
        for args in (["remote", "add", "gh", "git@github.com:acme/widgets.git"], ["config", "remote.pushDefault", "gh"]):
            subprocess.run(["git", *args], cwd=other, env=self.env, check=True)
        subprocess.run(
            ["git", "agent", "commit", "-q", "--allow-empty", "-m", "chore: upstream"],
            cwd=other, env=self.env, check=True, capture_output=True,
        )
        subprocess.run(["git", "push", "-q", "origin", "main"], cwd=other, env=self.env, check=True)
        self.agent("pull", "-q", "--rebase")
        self.assertEqual(self.fmt("HEAD~1", "%s"), "chore: upstream")
        self.assert_bot_unsigned("HEAD")
        self.assert_no_sign_attempts()

    def test_explicit_gpg_sign_flag_fails_instead_of_using_human_key(self) -> None:
        self.human_commit("base")
        (self.repo / "x").write_text("x")
        self.git("add", "x")
        res = self.agent("commit", "-S", "-m", "feat: x", check=False)
        self.assertNotEqual(res.returncode, 0)
        self.assert_no_sign_attempts()

    def test_rejects_non_commit_subcommands(self) -> None:
        for sub in ("push", "tag", "config"):
            res = self.agent(sub, check=False)
            self.assertEqual(res.returncode, 2, sub)
        self.assertEqual(self.agent(check=False).returncode, 2)

    def test_refuses_without_an_agent_identity_instead_of_guessing(self) -> None:
        self.git("remote", "set-url", "origin", "git@github.com:other-org/widgets.git")
        (self.repo / "f").write_text("f")
        self.git("add", "f")
        res = self.agent("commit", "-m", "feat: f", check=False)
        self.assertEqual(res.returncode, 3)
        self.assertIn("no agent identity is allowed to work on other-org/widgets", res.stderr)
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_push_remote_decides_the_identity(self) -> None:
        # A fork clone: origin is upstream (not in scope), the push default is the fork (in scope).
        self.git("remote", "set-url", "origin", "git@github.com:other-org/widgets.git")
        self.git("remote", "add", "fork", "git@github.com:acme/widgets.git")
        self.git("config", "remote.pushDefault", "fork")
        self.agent_commit("f")
        self.assert_bot_unsigned("HEAD")

    def test_invalid_config_is_an_error_not_a_fallback(self) -> None:
        self.config.write_text("version = 99\n")
        self.git("config", "agent.acme.name", "legacy[bot]")
        self.git("config", "agent.acme.email", "1+legacy[bot]@users.noreply.github.com")
        (self.repo / "f").write_text("f")
        self.git("add", "f")
        res = self.agent("commit", "-m", "feat: f", check=False)
        self.assertEqual(res.returncode, 1)
        self.assertIn("unsupported config version", res.stderr)

    def test_no_countersign_config_means_no_identity_even_with_legacy_git_settings(self) -> None:
        self.config.unlink()
        self.git("remote", "set-url", "origin", "git@github.com:Acme/widgets.git")
        self.git("config", "agent.acme.name", "example-agent[bot]")
        self.git("config", "agent.acme.email", BOT_EMAIL)
        (self.repo / "g").write_text("g")
        self.git("add", "g")
        res = self.agent("commit", "-m", "feat: g", check=False)
        self.assertEqual(res.returncode, 3)
        self.assertIn("identity import", res.stderr)
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
