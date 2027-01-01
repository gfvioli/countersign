"""The commit/push lock (#31, design 0004 R11) on adopted temporary repositories."""

from __future__ import annotations

import datetime as dt
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_override import PRINCIPAL, keygen, sign
from test_update import Base

from countersign import config, override, pathlock, presence, update
from countersign import templating as t
from countersign.pathlock import LockError

POLICY = ".countersign.toml"
HOOK = ".githooks/pre-push"
GUARD = "tools/countersign/guard.py"


class LockCase(Base):
    def setUp(self) -> None:
        super().setUp()
        self.write("CLEAN_ROOM.md", "rules\n")
        self.write("tools/wall.py", "wall\n")
        self.write(POLICY, self.read(POLICY).replace("locked_paths = []", 'locked_paths = ["CLEAN_ROOM.md"]')
                   .replace("extra_engines = []", 'extra_engines = ["tools/wall.py"]'))
        self.commit("policy")
        self.git("remote", "add", "origin", "git@github.com:acme/widgets.git")
        self.publish()
        self.git("checkout", "-q", "-b", "feat")

    def publish(self) -> None:
        """Pretend `main` is on GitHub as it is now."""
        self.git("update-ref", "refs/remotes/origin/main", "main")

    def write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def change(self, rel: str) -> None:
        self.write(rel, self.read(rel) + "# changed\n")

    def push(self, anchor: str = "origin/main") -> None:
        commits = self.git("rev-list", "--reverse", f"{anchor}..HEAD").split()
        pathlock.check_push("origin/main", self.git("rev-parse", anchor).strip(), commits)

    def assertRefused(self, call, *paths: str) -> str:
        with self.assertRaises(LockError) as caught:
            call()
        for p in paths:
            self.assertIn(p, str(caught.exception))
        return str(caught.exception)


class PushTests(LockCase):
    def test_ordinary_changes_pass(self) -> None:
        self.write("src/a.py", "x\n")
        self.commit("a")
        self.push()

    def test_every_kind_of_protected_path_is_refused(self) -> None:
        for path, rule in ((HOOK, pathlock.GUARD_RULE), (".claude/settings.json", pathlock.GUARD_RULE),
                           (POLICY, pathlock.GUARD_RULE), (GUARD, pathlock.GUARD_RULE),
                           ("tools/wall.py", pathlock.GUARD_RULE), ("CLEAN_ROOM.md", pathlock.LOCKED_RULE)):
            with self.subTest(path):
                self.git("reset", "-q", "--hard", "origin/main")
                self.change(path)
                self.commit("x")
                self.assertIn(f"{path} [{rule}]", self.assertRefused(self.push))

    def test_deleting_or_unsetting_the_exec_bit_is_refused(self) -> None:
        (self.repo / HOOK).chmod(0o644)
        (self.repo / "tools/wall.py").unlink()
        self.commit("x")
        self.assertRefused(self.push, HOOK, "tools/wall.py")

    def test_new_file_in_an_adapter_directory_is_refused(self) -> None:
        self.write(".pi/extensions/other.ts", "x\n")
        self.commit("x")
        self.assertRefused(self.push, ".pi/extensions/other.ts")

    def test_a_branch_cannot_unlock_itself(self) -> None:
        self.write(POLICY, self.read(POLICY).replace('locked_paths = ["CLEAN_ROOM.md"]', "locked_paths = []"))
        self.commit("unlock")
        self.change("CLEAN_ROOM.md")
        self.commit("use it")
        self.assertRefused(self.push, POLICY, "CLEAN_ROOM.md")

    def test_a_human_change_below_the_agents_commits_is_not_the_agents(self) -> None:
        self.change(HOOK)
        self.commit("human, signed")
        self.git("tag", "anchor")
        self.write("a.txt", "x\n")
        self.commit("agent")
        self.push("anchor")
        self.change(HOOK)
        self.commit("agent edits it further")
        self.assertRefused(lambda: self.push("anchor"), HOOK)

    def test_changes_from_a_newer_main_are_not_the_agents(self) -> None:
        self.write("a.txt", "x\n")
        self.commit("agent")
        self.git("checkout", "-q", "main")
        self.change(HOOK)
        self.commit("merged by a human")
        self.publish()
        self.git("checkout", "-q", "feat")
        self.push("origin/main~1")
        self.git("rebase", "-q", "origin/main")
        self.push()

    def test_a_policy_newer_than_the_tool_says_to_reinstall(self) -> None:
        self.git("checkout", "-q", "main")
        self.write(POLICY, self.read(POLICY).replace('"core", ', '"core", "from-the-future", '))
        self.commit("newer module")
        self.publish()
        self.git("checkout", "-q", "feat")
        self.write("a.txt", "x\n")
        self.commit("agent")
        text = self.assertRefused(self.push, "from-the-future", "uv tool install --reinstall")
        self.assertNotIn("a human fixes it", text)
        self.git("checkout", "-q", "main")
        for command in ("update", "status"):
            code, _, err = self.cli(command)
            self.assertEqual(code, 1)
            self.assertIn("uv tool install --reinstall", err, command)

    def test_repositories_that_have_not_adopted_are_not_locked(self) -> None:
        self.git("checkout", "-q", "main")
        self.git("rm", "-q", POLICY)
        self.commit("no policy")
        self.publish()
        self.change(HOOK)
        self.commit("adopting")
        self.push()


class UpdateOutput(LockCase):
    """The output of `countersign update` is accepted, and nothing else."""

    def setUp(self) -> None:
        super().setUp()
        self.git("checkout", "-q", "main")
        for rel in (POLICY, t.LOCK_FILE):
            self.write(rel, self.read(rel).replace(f'"{update.__version__}"', '"0.0.9"'))
        self.commit("pinned to an older version")
        self.publish()
        self.git("checkout", "-q", "-B", "feat")

        def edit(templates: Path) -> None:
            hook = templates / "managed" / HOOK
            hook.write_text(hook.read_text() + "# next release\n")

        self.release(edit)

    def test_update_output_is_accepted(self) -> None:
        update.run_update(self.repo)
        self.git("add", "-A")
        self.assertIn(HOOK, self.git("diff", "--cached", "--name-only"))
        self.assertIn(POLICY, self.git("diff", "--cached", "--name-only"))
        pathlock.check_commit(["-m", "x"], "origin")
        self.commit("update")
        self.push()

    def test_anything_on_top_of_it_is_refused(self) -> None:
        update.run_update(self.repo)
        self.change(HOOK)
        self.write(POLICY, self.read(POLICY).replace('extra_engines = ["tools/wall.py"]', "extra_engines = []"))
        self.commit("update")
        self.assertRefused(self.push, HOOK, POLICY)

    def test_overwriting_a_modified_file_needs_a_human(self) -> None:
        self.git("checkout", "-q", "main")
        self.change(HOOK)
        self.commit("the project's own change")
        self.publish()
        self.git("checkout", "-q", "-B", "feat")
        update.run_update(self.repo, force=True)
        self.commit("update --force")
        self.assertRefused(self.push, HOOK)


class CommitTests(LockCase):
    def test_staged_all_and_pathspec_forms(self) -> None:
        self.write("a.txt", "x\n")
        self.git("add", "a.txt")
        self.change(HOOK)
        pathlock.check_commit(["-m", "x"], "origin")  # not staged: not part of the commit
        for args in (["-a", "-m", "x"], ["-am", "x"], ["-m", "x", HOOK], ["-m", "x", "--", ".githooks"]):
            self.assertRefused(lambda args=args: pathlock.check_commit(args, "origin"), HOOK)
        self.git("add", HOOK)
        self.assertRefused(lambda: pathlock.check_commit(["-m", "x"], "origin"), HOOK)

    def test_staged_change_hidden_by_a_clean_working_tree(self) -> None:
        original = self.read(HOOK)
        self.change(HOOK)
        self.git("add", HOOK)
        self.write(HOOK, original)
        self.assertRefused(lambda: pathlock.check_commit(["-m", "x"], "origin"), HOOK)

    def test_rename_out_of_a_locked_path(self) -> None:
        self.git("mv", "CLEAN_ROOM.md", "OTHER.md")
        self.assertRefused(lambda: pathlock.check_commit(["-m", "x"], "origin"), "CLEAN_ROOM.md")

    def test_works_from_a_subdirectory(self) -> None:
        import os

        self.change(HOOK)
        os.chdir(self.repo / "tools")
        self.assertRefused(lambda: pathlock.check_commit(["-am", "x"], "origin"), HOOK)


@unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen not installed")
class OverrideTests(LockCase):
    def test_a_signed_override_unlocks_only_locked_paths(self) -> None:
        paths = config.default_paths()
        key = keygen(self.tmp / "human")
        anchor = presence.trust_anchor(paths)
        anchor.parent.mkdir(parents=True)
        anchor.write_text(f"{PRINCIPAL} {(self.tmp / 'human.pub').read_text()}")
        self.change("CLEAN_ROOM.md")
        self.commit("x")
        self.assertIn("countersign override", self.assertRefused(self.push))

        payload = override.make_payload(pathlock.LOCKED_RULE, "acme/widgets", 1800, "edit", PRINCIPAL,
                                        now=dt.datetime.now(dt.UTC))
        data = override.canonical(payload)
        override.write_override(paths, data, sign(data, key))
        self.push()
        self.assertIn("override.used", (paths.state_dir / "audit.log").read_text())

        self.change("tools/wall.py")
        self.commit("y")
        self.assertNotIn("CLEAN_ROOM.md", self.assertRefused(self.push, "tools/wall.py"))


if __name__ == "__main__":
    unittest.main()
