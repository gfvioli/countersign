"""`countersign update`, `status` and `eject` (design 0003) on adopted temporary repositories.
A "new release" is simulated by rendering from a modified copy of the package."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from countersign import cli, update
from countersign import templating as t
from countersign.project import parse_project

ROOT = Path(__file__).resolve().parents[1]


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(t.use_source, None)
        self.repo = self.tmp / "widgets"
        self.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        patcher = mock.patch.dict(os.environ, {**env, "HOME": str(self.tmp / "home"), "GIT_CONFIG_NOSYSTEM": "1"},
                                  clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        old = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Alice")
        self.git("config", "user.email", "alice@example.com")
        self.git("config", "commit.gpgsign", "false")
        self.assertEqual(self.cli("adopt", "--maintainer", "alice")[0], 0)
        self.commit("adopt")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout

    def commit(self, msg: str) -> None:
        self.git("add", "-A")
        # adopt installed countersign's commit-msg hook: DCO + Conventional Commits.
        self.git("commit", "-q", "-s", "-m", f"chore: {msg}")

    def cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def release(self, edit) -> Path:
        """A copy of the package with `edit(templates_dir)` applied, used as the render source."""
        src = self.tmp / "release" / "countersign"
        shutil.copytree(ROOT / "src" / "countersign", src, ignore=shutil.ignore_patterns("__pycache__"))
        edit(src / "templates")
        t.use_source(src)
        return src

    def read(self, rel: str) -> str:
        return (self.repo / rel).read_text()


class UpdateTests(Base):
    def test_nothing_to_do(self) -> None:
        result = update.run_update(self.repo)
        self.assertEqual(result.written, ())
        self.assertTrue(all(c.status == "unchanged" for c in result.changes))

    def test_unmodified_content_follows_the_new_release(self) -> None:
        def edit(tpl: Path) -> None:
            hook = tpl / "managed" / ".githooks" / "pre-push"
            hook.write_text(hook.read_text() + "# v2\n")
            rules = tpl / "blocks" / "AGENTS.md" / "core-rules.md"
            rules.write_text(rules.read_text() + "\n- v2 rule\n")

        self.release(edit)
        (self.repo / "AGENTS.md").write_text(self.read("AGENTS.md") + "\n## Project notes\n")
        self.commit("notes")
        result = update.run_update(self.repo, version="0.2.0")
        self.assertIn(".githooks/pre-push", result.written)
        self.assertTrue(self.read(".githooks/pre-push").endswith("# v2\n"))
        self.assertTrue(os.access(self.repo / ".githooks/pre-push", os.X_OK))
        agents = self.read("AGENTS.md")
        self.assertIn("- v2 rule", agents)
        self.assertIn("## Project notes", agents, "the project's part of the file is kept")
        self.assertEqual(parse_project(tomllib.loads(self.read(".countersign.toml"))).countersign, "0.2.0")
        version, rows = t.parse_lock(self.read(".countersign.lock"))
        self.assertEqual(version, "0.2.0")
        self.assertEqual(rows[(".githooks/pre-push", None)].sha256, t.sha256(self.read(".githooks/pre-push")))
        self.assertEqual(update.run_update(self.repo, version="0.2.0", require_clean=False).written, ())

    def test_local_modifications_are_reported_kept_and_stay_flagged(self) -> None:
        (self.repo / ".githooks/pre-push").write_text("#!/bin/sh\necho local\n")
        self.commit("local hook")
        self.release(lambda tpl: (tpl / "managed/.githooks/pre-push").write_text("#!/bin/sh\necho v2\n"))
        result = update.run_update(self.repo, version="0.2.0")
        self.assertEqual([c.path for c in result.modified], [".githooks/pre-push"])
        self.assertEqual(self.read(".githooks/pre-push"), "#!/bin/sh\necho local\n")
        self.commit("update")
        st = update.status(self.repo)
        self.assertEqual([c.path for c in st.drift], [".githooks/pre-push"], "still flagged after the update")
        forced = update.run_update(self.repo, force=True, version="0.2.0")
        self.assertIn(".githooks/pre-push", forced.written)
        self.assertEqual(self.read(".githooks/pre-push"), "#!/bin/sh\necho v2\n")

    def test_content_no_longer_shipped_is_removed_only_when_unmodified(self) -> None:
        policy = self.read(".countersign.toml").replace('"harness:pi", ', "")
        (self.repo / ".countersign.toml").write_text(policy)
        codeowners = next(e for e in t.MANIFEST if e.path == ".github/CODEOWNERS")
        (self.repo / ".github/CODEOWNERS").write_text("/docs/ @carol\n" + self.read(".github/CODEOWNERS"))
        self.commit("drop pi, own CODEOWNERS lines")
        with mock.patch.object(t, "selected", lambda p, _sel=t.selected: [e for e in _sel(p) if e != codeowners]):
            result = update.run_update(self.repo)
        self.assertFalse((self.repo / ".pi/extensions/countersign.ts").exists())
        self.assertEqual(self.read(".github/CODEOWNERS"), "/docs/ @carol\n", "only the block is removed")
        _, rows = t.parse_lock(self.read(".countersign.lock"))
        self.assertNotIn((".pi/extensions/countersign.ts", None), rows)
        self.assertTrue({"remove"} <= {c.status for c in result.changes})

    def test_refusals(self) -> None:
        (self.repo / "dirty.txt").write_text("x")
        with self.assertRaises(update.UpdateError) as ctx:
            update.run_update(self.repo)
        self.assertIn("not clean", str(ctx.exception))
        (self.repo / "dirty.txt").unlink()
        (self.repo / ".countersign.toml").write_text(self.read(".countersign.toml").replace(
            f'countersign = "{update.__version__}"', 'countersign = "9.9.9"'))
        self.commit("pin the future")
        with self.assertRaises(update.UpdateError) as ctx:
            update.run_update(self.repo)
        self.assertIn(">= 9.9.9", str(ctx.exception))

    def test_broken_markers_stop_the_update(self) -> None:
        begin, _ = t.markers("AGENTS.md", "core-rules")
        (self.repo / "AGENTS.md").write_text(self.read("AGENTS.md") + f"\n{begin}\n")
        self.commit("break markers")
        self.release(lambda tpl: None)
        with self.assertRaises(t.TemplateError):
            update.run_update(self.repo)

    def test_version_ordering(self) -> None:
        self.assertLess(update.version_key("0.1.0.dev0"), update.version_key("0.1.0"))
        self.assertLess(update.version_key("0.1.0rc1"), update.version_key("0.1.0"))
        self.assertLess(update.version_key("0.1.9"), update.version_key("0.2.0"))


class StatusAndEject(Base):
    def test_status(self) -> None:
        code, out, _ = self.cli("status")
        self.assertEqual(code, 0, out)
        self.assertIn("matches the installed version", out)
        self.assertIn("git hooks: active", out)
        (self.repo / "scripts/install-hooks.sh").write_text("#!/bin/sh\n")
        code, out, _ = self.cli("status", "--json")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["drift"][0]["path"], "scripts/install-hooks.sh")

    def test_eject_keeps_every_other_lock_row(self) -> None:
        (self.repo / ".githooks/pre-push").write_text("#!/bin/sh\necho local\n")  # an unrelated modification
        before = t.parse_lock(self.read(".countersign.lock"))[1]
        update.eject(self.repo, "scripts/install-hooks.sh")
        policy = parse_project(tomllib.loads(self.read(".countersign.toml")))
        self.assertEqual(policy.ejected, ("scripts/install-hooks.sh",))
        after = t.parse_lock(self.read(".countersign.lock"))[1]
        self.assertNotIn(("scripts/install-hooks.sh", None), after)
        self.assertEqual(after[(".githooks/pre-push", None)], before[(".githooks/pre-push", None)],
                         "ejecting one path must not bless another path's local change")
        self.assertIn(".githooks/pre-push", [c.path for c in update.status(self.repo).drift])
        with self.assertRaises(update.UpdateError):
            update.eject(self.repo, "README.md")
        with self.assertRaises(update.UpdateError):
            update.eject(self.repo, "../outside")

    def test_cli_eject_and_from_source_need_presence(self) -> None:
        with mock.patch.object(cli, "require_human", return_value=(None, 3)) as req:
            self.assertEqual(self.cli("eject", "scripts/install-hooks.sh")[0], 3)
        req.assert_called_once()
        self.assertNotIn("install-hooks", self.read(".countersign.toml").split("ejected")[1].split("\n")[0])
        code, _, err = self.cli("update", "--from-source")
        self.assertEqual(code, 2)
        self.assertIn("countersign checkout", err)


if __name__ == "__main__":
    unittest.main()
