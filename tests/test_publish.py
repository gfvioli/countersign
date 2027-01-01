"""`countersign update --branch` and `--open-pr` (#54) against a local bare remote. Pushing and opening
the PR are recorded, not run: they need GitHub."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_update import Base

from countersign import __version__, cli, publish

HOOK = ".githooks/pre-push"
BRANCH = f"countersign/update-{__version__}"
BOT = "1000001+example-agent[bot]@users.noreply.github.com"


class PublishTests(Base):
    def setUp(self) -> None:
        super().setUp()
        for rel in (".countersign.toml", ".countersign.lock"):
            (self.repo / rel).write_text(self.read(rel).replace(f'"{__version__}"', '"0.0.9"'))
        self.commit("pinned to an older version")
        # Fetches come from a local bare repository; the push URL, which decides the identity, is GitHub's.
        self.remote = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.git("remote", "add", "origin", str(self.remote))
        self.git("remote", "set-url", "--push", "origin", "git@github.com:acme/widgets.git")
        self.publish_main("main")
        self.git("switch", "-q", "-c", "work")
        cfg = self.tmp / "home/.config/countersign/config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('version = 1\n[[agent]]\nname = "example"\napp_owner = "acme"\napp_id = 1\n'
                       'app_slug = "example-agent"\nbot_user_id = 1000001\nscopes = ["acme/*"]\n')
        self.config = cfg
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        self.fail = ""

        def newer(templates: Path) -> None:
            hook = templates / "managed" / HOOK
            hook.write_text(hook.read_text() + "# next release\n")

        self.release(newer)

    def publish_main(self, ref: str) -> None:
        self.git("-c", "core.hooksPath=/dev/null", "push", "-q", str(self.remote), f"{ref}:main")
        self.git("fetch", "-q", "origin")

    def record(self, cmd: list[str], root: Path, env: dict[str, str]) -> int:
        self.calls.append(cmd)
        self.envs.append(env)
        return 1 if self.fail and self.fail in " ".join(cmd) else 0

    def update(self, *args: str) -> tuple[int, str, str]:
        real = publish.open_pr
        with mock.patch.object(publish, "open_pr", lambda *a: real(*a, run=self.record)), \
                mock.patch.object(cli, "__version__", __version__):
            return self.cli("update", *args)

    def branch(self) -> str:
        return self.git("branch", "--show-current").strip()

    def test_branch_starts_from_the_remote_default_branch(self) -> None:
        (self.repo / "a.txt").write_text("unrelated work\n")
        self.commit("work in progress")
        code, _, err = self.update("--branch")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.branch(), BRANCH)
        self.assertFalse((self.repo / "a.txt").exists())
        self.assertIn("# next release", self.read(HOOK))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"), "nothing is committed")
        self.assertEqual(self.calls, [])

    def test_open_pr_acts_as_the_agent(self) -> None:
        code, _, err = self.update("--open-pr")
        self.assertEqual(code, 0, err)
        commit, push, pr = self.calls
        self.assertEqual(commit[1:4], ["-m", "countersign.git_agent", "commit"])
        self.assertEqual(push[1:], ["-m", "countersign.git_agent_push", "--base", "main"])
        self.assertEqual(pr[3:8], ["exec", "--", "gh", "pr", "create"])
        self.assertEqual(pr[pr.index("--head") + 1], BRANCH)
        self.assertNotIn("-S", commit)
        staged = self.git("diff", "--cached", "--name-only").split()
        self.assertEqual(set(staged), {HOOK, ".countersign.toml", ".countersign.lock"})

    def test_the_agents_commit_is_real_and_passes_the_lock(self) -> None:
        """Runs the real commit step: the hook, the bot identity and the commit lock."""
        real = publish._run

        def run(cmd: list[str], root: Path, env: dict[str, str]) -> int:
            self.calls.append(cmd)
            # The child renders from the modified templates too, like a newer installed tool.
            env = {**env, "PYTHONPATH": str(self.tmp / "release")}
            return real(cmd, root, env) if "countersign.git_agent" in cmd else 0

        opened = publish.open_pr
        with mock.patch.object(publish, "open_pr", lambda *a: opened(*a, run=run)):
            code, _, err = self.cli("update", "--open-pr")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.git("log", "-1", "--format=%ae|%ce|%s").strip(),
                         f"{BOT}|{BOT}|chore(countersign): update to {__version__}")
        self.assertEqual(len(self.calls), 3)

    def test_as_human_needs_presence_and_uses_the_humans_tools(self) -> None:
        with mock.patch.object(cli, "require_human", return_value=(None, 3)):
            self.assertEqual(self.update("--open-pr", "--as-human")[0], 3)
        self.assertEqual((self.branch(), self.calls), ("work", []))
        self.config.unlink()  # no agent identity is needed
        with mock.patch.object(cli, "require_human", return_value=(object(), 0)), \
                mock.patch.dict("os.environ", {"GH_TOKEN": "left-over"}):
            code, _, err = self.update("--open-pr", "--as-human")
        self.assertEqual(code, 0, err)
        commit, push, pr = self.calls
        self.assertEqual(commit[:2], ["git", "commit"])
        self.assertIn("-S", commit)
        self.assertEqual(push, ["git", "push", "--quiet", "-u", "origin", BRANCH])
        self.assertEqual(pr[:3], ["gh", "pr", "create"])
        self.assertTrue(all("GH_TOKEN" not in e for e in self.envs))

    def test_invalid_combinations_and_abbreviations(self) -> None:
        for args in (["--as-human"], ["--from-source", "--open-pr"], ["--from-source", "--branch"]):
            self.assertEqual(self.update(*args)[0], 2, args)
        for args in (["--open-pr", "--as-h"], ["--from-s"]):  # would slip past the guard's pattern
            with self.assertRaises(SystemExit):
                self.update(*args)
        self.assertEqual(self.branch(), "work")

    def test_nothing_is_touched_when_it_cannot_start(self) -> None:
        self.config.unlink()
        code, _, err = self.update("--open-pr")
        self.assertEqual(code, 1)
        self.assertIn("no agent identity", err)
        (self.repo / "dirty.txt").write_text("x")
        self.assertIn("not clean", self.update("--branch")[2])
        (self.repo / "dirty.txt").unlink()
        self.git("branch", BRANCH)
        self.assertIn("already exists", self.update("--branch")[2])
        self.assertEqual((self.branch(), self.calls), ("work", []))

    def test_up_to_date_removes_the_branch_again(self) -> None:
        self.update("--branch")
        self.commit("update")
        self.publish_main("HEAD")
        self.git("switch", "-q", "work")
        self.git("branch", "-q", "-D", BRANCH)
        code, out, err = self.update("--open-pr")
        self.assertEqual(code, 0, err)
        self.assertIn("Nothing to update", out)
        self.assertEqual((self.branch(), self.calls), ("work", []))
        self.assertEqual(self.git("branch", "--list", BRANCH), "")

    def test_modified_files_stop_it_before_committing(self) -> None:
        self.git("switch", "-q", "main")
        (self.repo / HOOK).write_text(self.read(HOOK) + "# ours\n")
        self.commit("our own change")
        self.publish_main("main")
        code, _, err = self.update("--open-pr")
        self.assertEqual(code, 3)
        self.assertIn("no pull request opened", err)
        self.assertEqual(self.calls, [])

    def test_a_failing_step_stops_and_says_where(self) -> None:
        self.fail = "git_agent_push"
        code, _, err = self.update("--open-pr")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls), 2)
        self.assertIn("the push step failed", err)
        self.assertIn("done so far: commit", err)


if __name__ == "__main__":
    unittest.main()
