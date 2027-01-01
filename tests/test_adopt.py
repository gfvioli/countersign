"""`countersign adopt` (design 0003) against real temporary git repositories."""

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

from countersign import adopt, cli
from countersign import templating as t
from countersign.project import parse_project

ROOT = Path(__file__).resolve().parents[1]


class AdoptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "widgets"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.repo, check=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        patcher = mock.patch.dict(os.environ, {**env, "HOME": str(self.tmp / "home"), "GIT_CONFIG_NOSYSTEM": "1"},
                                  clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        old = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, old)

    def adopt(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["adopt", *args])
        return code, out.getvalue(), err.getvalue()

    def read(self, rel: str) -> str:
        return (self.repo / rel).read_text()

    def test_fresh_repository(self) -> None:
        code, out, err = self.adopt("--maintainer", "alice", "--accepted-bot", "alice-agent[bot]")
        self.assertEqual(code, 0, err)
        policy = parse_project(tomllib.loads(self.read(".countersign.toml")))
        self.assertEqual((policy.name, policy.maintainers, policy.engine), ("widgets", ("alice",), "vendored"))
        self.assertEqual(policy.accepted_bots, ("alice-agent[bot]",))
        self.assertIn("python3 tools/countersign/guard.py".split()[0], self.read(".pi/extensions/countersign.ts"))
        self.assertEqual(self.read("tools/countersign/guard.py"), (ROOT / "src/countersign/guard.py").read_text())
        self.assertIn("* @alice", self.read(".github/CODEOWNERS"))
        contributing = self.read("CONTRIBUTING.md")
        self.assertTrue(contributing.startswith("# Contributing to widgets\n\n<!-- countersign:begin contributing"))
        self.assertNotIn("@@{", contributing)
        agents = self.read("AGENTS.md")
        self.assertIn("countersign:begin core-rules", agents)
        self.assertIn("## 8. Repository map", agents)
        self.assertTrue(os.access(self.repo / ".githooks/pre-push", os.X_OK))
        self.assertTrue(os.access(self.repo / "scripts/check.sh", os.X_OK))
        hooks = subprocess.run(["git", "config", "core.hooksPath"], capture_output=True, text=True, check=True)
        self.assertEqual(hooks.stdout.strip(), ".githooks")
        claude = json.loads(self.read(".claude/settings.json"))
        self.assertIn("tools/countersign/guard.py", claude["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        _, rows = t.parse_lock(self.read(".countersign.lock"))
        self.assertIn(("AGENTS.md", "core-rules"), rows)
        self.assertNotIn(("CLAUDE.md", None), rows)

        # Session handovers stay local: no committed session logs, and the notes file is ignored.
        self.assertFalse((self.repo / "docs/sessions").exists())
        subprocess.run(["git", "check-ignore", "-q", "HANDOVER.local.md"], cwd=self.repo, check=True)

        # Idempotent: a second run plans nothing and writes nothing.
        before = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git/" not in str(p)}
        code, out, _ = self.adopt()
        self.assertEqual(code, 0)
        self.assertIn("wrote 0 file(s)", out)
        after = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and ".git/" not in str(p)}
        self.assertEqual(before, after)

    def test_existing_project_files_are_merged_not_clobbered(self) -> None:
        (self.repo / "AGENTS.md").write_text("# Widgets agents\n\nOur own rules.\n")
        (self.repo / ".claude").mkdir()
        mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "tools/clean-room/wall.py claude"}]}
        (self.repo / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [mine]}}))
        (self.repo / "docs").mkdir()
        (self.repo / "docs/status.md").write_text("our status\n")
        (self.repo / ".gitignore").write_text("/build/")
        code, out, err = self.adopt("--maintainer", "alice")
        self.assertEqual(code, 0, err)
        agents = self.read("AGENTS.md")
        self.assertTrue(agents.startswith("# Widgets agents\n\nOur own rules.\n\n<!-- countersign:begin core-rules"))
        self.assertEqual(json.loads(self.read(".claude/settings.json"))["hooks"]["PreToolUse"][1], mine)
        self.assertEqual(self.read("docs/status.md"), "our status\n", "seeded files are never touched")
        self.assertTrue(self.read(".gitignore").startswith("/build/\n\n# countersign:begin local"))

    def test_conflicts_write_nothing_until_resolved(self) -> None:
        (self.repo / ".githooks").mkdir()
        (self.repo / ".githooks/pre-push").write_text("#!/bin/sh\necho ours\n")
        code, _, err = self.adopt("--maintainer", "alice")
        self.assertEqual(code, 3)
        self.assertIn("conflicts, nothing written", err)
        self.assertFalse((self.repo / ".countersign.toml").exists())
        self.assertFalse((self.repo / "AGENTS.md").exists())
        with self.assertRaises(adopt.AdoptError):
            adopt.resolve_conflicts(adopt.plan(self.repo, parse_project(
                {"countersign": "0.1.0", "project": {"name": "w", "maintainers": ["a"]}}), False), True, True)

        code, _, err = self.adopt("--maintainer", "alice", "--adopt-existing")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read(".githooks/pre-push"), "#!/bin/sh\necho ours\n")
        self.assertIn(".githooks/pre-push", parse_project(tomllib.loads(self.read(".countersign.toml"))).ejected)
        self.assertNotIn((".githooks/pre-push", None), t.parse_lock(self.read(".countersign.lock"))[1])

    def test_overwrite(self) -> None:
        (self.repo / ".githooks").mkdir()
        (self.repo / ".githooks/pre-push").write_text("ours\n")
        code, _, err = self.adopt("--maintainer", "alice", "--overwrite")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read(".githooks/pre-push"), (ROOT / ".githooks/pre-push").read_text())

    def test_broken_files_must_be_fixed_by_hand(self) -> None:
        begin, _ = t.markers("AGENTS.md", "core-rules")
        (self.repo / "AGENTS.md").write_text(f"{begin}\nhalf a block\n")
        for flag in ("--overwrite", "--adopt-existing"):
            code, _, err = self.adopt("--maintainer", "alice", flag)
            self.assertEqual(code, 1, err)
            self.assertIn("fix these by hand", err)
        (self.repo / "AGENTS.md").unlink()
        (self.repo / ".agents").mkdir()
        (self.repo / ".agents/hooks.json").write_text("{nope")
        code, _, err = self.adopt("--maintainer", "alice", "--overwrite")
        self.assertEqual(code, 1)
        self.assertEqual(self.read(".agents/hooks.json"), "{nope")

    def test_dry_run_and_missing_maintainer(self) -> None:
        code, out, _ = self.adopt("--maintainer", "alice", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("create    AGENTS.md", out)
        self.assertEqual([p.name for p in self.repo.iterdir()], [".git"])
        code, _, err = self.adopt()
        self.assertEqual(code, 1)
        self.assertIn("--maintainer", err)

    def test_defaults_come_from_the_identities(self) -> None:
        cfg = Path(os.environ["HOME"]) / ".config" / "countersign" / "config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('version = 1\n[human]\ngithub_login = "alice"\nname = "A"\nemail = "a@e"\nsigning_key = "/k.pub"\n'
                       '[[agent]]\nname = "acme"\napp_owner = "acme"\napp_id = 1\napp_slug = "acme-agent"\n'
                       'bot_user_id = 2\nscopes = ["acme/*"]\n')
        subprocess.run(["git", "remote", "add", "origin", "git@github.com:acme/widgets.git"], check=True)
        code, _, err = self.adopt()
        self.assertEqual(code, 0, err)
        policy = parse_project(tomllib.loads(self.read(".countersign.toml")))
        self.assertEqual((policy.maintainers, policy.accepted_bots), (("alice",), ("acme-agent[bot]",)))


class SelfAdoption(unittest.TestCase):
    """countersign adopts itself (design 0003): every managed file, block and hook entry at the
    repository root must match what the package's templates render for its own .countersign.toml.
    A template change without the matching root change fails here; the human renders the root
    copies (`countersign update --from-source`, #17) before merging."""

    def test_the_root_has_no_drift_from_the_templates(self) -> None:
        from countersign.project import load_project

        project = load_project(ROOT)
        self.assertEqual(project.engine, "installed")
        drift = {a.entry.path: a.status for a in adopt.plan(ROOT, project, True).actions
                 if a.status not in ("unchanged", "keep")}
        self.assertEqual(drift, {}, "root files differ from src/countersign/templates/")

    def test_the_lock_matches_the_root(self) -> None:
        from countersign.project import load_project

        project = load_project(ROOT)
        _, rows = t.parse_lock((ROOT / t.LOCK_FILE).read_text())
        for a in adopt.plan(ROOT, project, True).actions:
            if a.entry.kind != t.SEEDED:
                self.assertEqual(rows[(a.entry.path, a.entry.block)].sha256, t.sha256(a.owned), a.entry.path)

if __name__ == "__main__":
    unittest.main()
