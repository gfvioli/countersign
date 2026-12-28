"""Managed content (design 0003): `.countersign.toml`, the manifest, rendering, blocks, JSON hook
entries and the lock."""

from __future__ import annotations

import json
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path

from countersign import templating as t
from countersign.project import ProjectConfig, ProjectConfigError, dump_project, parse_project

ROOT = Path(__file__).resolve().parents[1]
BASE = {"countersign": "0.1.0", "project": {"name": "widgets", "maintainers": ["alice", "bob"]}}


def project(**kw) -> ProjectConfig:
    return replace(parse_project(BASE), **kw)


def entry(path: str, engine: str | None = None) -> t.Entry:
    return next(e for e in t.MANIFEST if e.path == path and e.engine in (None, engine))


class ProjectConfigTests(unittest.TestCase):
    def test_defaults_and_round_trip(self) -> None:
        p = parse_project(BASE)
        self.assertEqual((p.engine, p.default_branch, p.modules), ("vendored", "main", t.MANIFEST and p.modules))
        self.assertIn("core", p.modules)
        full = replace(p, accepted_bots=("alice-agent[bot]",), extra_engines=("tools/clean-room/wall.py",),
                       locked_paths=("CLEAN_ROOM.md",), ejected=("scripts/install-hooks.sh",), engine="installed")
        self.assertEqual(parse_project(tomllib.loads(dump_project(full))), full)

    def test_rejections(self) -> None:
        bad = [
            ({**BASE, "countersign": "latest"}, "version"),
            ({**BASE, "modules": ["core", "telemetry"]}, "unknown modules"),
            ({**BASE, "modules": ["adr"]}, "core"),
            ({**BASE, "project": {"name": "w", "maintainers": []}}, "at least one"),
            ({**BASE, "project": {"name": "w", "maintainers": ["alice-agent[bot]"]}}, "human"),
            ({**BASE, "agents": {"accepted_bots": ["alice"]}}, "bot login"),
            ({**BASE, "guard": {"engine": "magic"}}, "engine"),
            ({**BASE, "guard": {"locked_paths": ["../outside"]}}, "inside the repository"),
            ({**BASE, "guard": {"extra_engines": ["/abs/wall.py"]}}, "inside the repository"),
            ({**BASE, "ejected": ["~/x"]}, "inside the repository"),
            ({**BASE, "project": {"name": "w", "maintainers": ["a"], "default_branch": "bad branch"}}, "branch"),
        ]
        for data, needle in bad:
            with self.assertRaises(ProjectConfigError, msg=str(data)) as ctx:
                parse_project(data)
            self.assertIn(needle, str(ctx.exception))


class ManifestTests(unittest.TestCase):
    def test_selftest_renders_every_entry_for_both_engines(self) -> None:
        self.assertGreater(t.selftest(), 20)

    def test_selection_by_module_engine_and_ejection(self) -> None:
        paths = {e.path for e in t.selected(project(modules=("core",)))}
        self.assertIn("AGENTS.md", paths)
        self.assertNotIn(".github/workflows/adr-accept.yml", paths)
        self.assertNotIn(".pi/extensions/countersign.ts", paths)
        both = t.selected(project())
        self.assertEqual(len([e for e in both if e.path == ".pi/extensions/countersign.ts"]), 1)
        self.assertNotIn("scripts/install-hooks.sh", {e.path for e in t.selected(project(ejected=("scripts/install-hooks.sh",)))})

    def test_rendering_uses_project_values_and_leaves_shell_dollars_alone(self) -> None:
        p = project()
        codeowners = t.render(entry(".github/CODEOWNERS"), p)
        self.assertIn("* @alice @bob", codeowners)
        wf = t.render(entry(".github/workflows/adr-accept.yml"), p)
        self.assertIn("vars.ADR_APPROVERS || 'alice,bob'", wf)
        self.assertIn('git show "$BASE:tools/countersign/accept.py"', wf)
        self.assertIn("${{ github.event.review.user.login }}", wf)
        hook = t.render(entry(".githooks/pre-push"), p)
        self.assertEqual(hook, (ROOT / ".githooks/pre-push").read_text())
        self.assertEqual(t.render(entry("tools/countersign/guard.py"), p), (ROOT / "src/countersign/guard.py").read_text())

    def test_adapters_follow_the_guard_engine(self) -> None:
        vendored, installed = project(), project(engine="installed")
        claude_v = json.loads(t.render(entry(".claude/settings.json", "vendored"), vendored))
        self.assertIn("tools/countersign/guard.py", claude_v["hooks"][0]["command"])
        claude_i = json.loads(t.render(entry(".claude/settings.json", "installed"), installed))
        self.assertIn("countersign guard claude-hook", claude_i["hooks"][0]["command"])
        self.assertIn("https://github.com/gfvioli/countersign", claude_i["hooks"][0]["command"])
        pi_v = t.render(entry(".pi/extensions/countersign.ts", "vendored"), vendored)
        self.assertIn('join("tools", "countersign", "guard.py")', pi_v)
        # countersign's own adapters are the installed variant (design 0004).
        self.assertEqual(t.render(entry(".pi/extensions/countersign.ts", "installed"), installed),
                         (ROOT / ".pi/extensions/countersign.ts").read_text())
        root_claude = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]["PreToolUse"][0]
        self.assertEqual(json.loads(t.render(entry(".claude/settings.json", "installed"), installed)), root_claude)

    def test_core_rules_are_generic(self) -> None:
        body = t.render(entry("AGENTS.md"), project())
        self.assertIn("## 1. Human authority & hard boundaries", body)
        self.assertNotIn("## 7.", body)
        for needle in ("gfvioli", "piagent", "src/countersign", "Gian"):
            self.assertNotIn(needle, body)

    def test_unknown_template_variables_fail(self) -> None:
        with self.assertRaises(t.TemplateError):
            t.render_text("hello @@{nope}", project().variables(), "x")
        self.assertEqual(t.render_text("$HOME @@{project_name}", project().variables(), "x"), "$HOME widgets")


class BlockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = project()
        self.e = entry("AGENTS.md")

    def test_seed_when_missing_then_replace_in_place(self) -> None:
        text = t.apply_block(None, self.e, "rules v1\n", self.p)
        self.assertTrue(text.startswith("# Instructions for AI Agents"))
        self.assertIn("## 8. Repository map", text)
        self.assertEqual(t.extract_block(text, "AGENTS.md", "core-rules"), "rules v1\n")
        edited = text.replace("## 8. Repository map", "## 8. Repository map\n- project notes")
        updated = t.apply_block(edited, self.e, "rules v2\n", self.p)
        self.assertEqual(t.extract_block(updated, "AGENTS.md", "core-rules"), "rules v2\n")
        self.assertIn("- project notes", updated)
        self.assertEqual(updated.replace("rules v2", "rules v1"), edited)

    def test_seeded_agents_md_has_one_separator_after_the_block(self) -> None:
        text = t.apply_block(None, self.e, t.render(self.e, self.p), self.p)
        self.assertIn("---\n<!-- countersign:end core-rules -->\n\n## 7.", text)
        self.assertNotIn("<!-- countersign:end core-rules -->\n\n---", text)

    def test_append_to_an_existing_file_without_markers(self) -> None:
        text = t.apply_block("# My project\n\nOwn rules.\n", self.e, "rules\n", self.p)
        self.assertTrue(text.startswith("# My project\n\nOwn rules.\n\n<!-- countersign:begin core-rules"))
        e = entry(".github/CODEOWNERS")
        co = t.apply_block("/docs/ @carol\n", e, "* @alice\n", self.p)
        self.assertIn("# countersign:begin maintainers", co)
        self.assertEqual(t.extract_block(co, ".github/CODEOWNERS", "maintainers"), "* @alice\n")

    def test_broken_markers_are_reported_with_line_numbers(self) -> None:
        begin, end = t.markers("AGENTS.md", "core-rules")
        for text in (f"{begin}\nx\n", f"x\n{end}\n", f"{begin}\n{begin}\n{end}\n", f"{end}\nx\n{begin}\n"):
            with self.assertRaises(t.TemplateError) as ctx:
                t.apply_block(text, self.e, "y\n", self.p)
            self.assertIn("line", str(ctx.exception))


class EntriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = project()

    def test_claude_hook_entry_is_merged_and_other_hooks_kept(self) -> None:
        e = entry(".claude/settings.json", "vendored")
        frag = t.render(e, self.p)
        mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "tools/clean-room/wall.py claude"}]}
        existing = json.dumps({"permissions": {"allow": ["Read"]}, "hooks": {"PreToolUse": [mine],
                                                                            "PostToolUse": [{"x": 1}]}})
        out = json.loads(t.apply_entries(existing, e, frag))
        self.assertEqual(out["permissions"], {"allow": ["Read"]})
        self.assertEqual(out["hooks"]["PostToolUse"], [{"x": 1}])
        self.assertEqual(out["hooks"]["PreToolUse"][1], mine)
        self.assertEqual(t.extract_entries(json.dumps(out), e), frag)
        # Re-applying (or switching engines) replaces countersign's entry instead of duplicating it.
        other = t.render(entry(".claude/settings.json", "installed"), project(engine="installed"))
        again = json.loads(t.apply_entries(json.dumps(out), e, other))
        self.assertEqual(len(again["hooks"]["PreToolUse"]), 2)
        self.assertNotIn("$schema", json.dumps(again), "no custom keys are added")

    def test_antigravity_group_and_new_files(self) -> None:
        e = entry(".agents/hooks.json", "vendored")
        frag = t.render(e, self.p)
        out = json.loads(t.apply_entries(json.dumps({"clean-room-wall": {"PreToolUse": []}}), e, frag))
        self.assertEqual(set(out), {"clean-room-wall", "countersign"})
        self.assertEqual(json.loads(t.apply_entries(None, e, frag)), {"countersign": json.loads(frag)})
        self.assertIsNone(t.extract_entries("{}", e))

    def test_unparseable_settings_are_never_overwritten(self) -> None:
        for e in (entry(".claude/settings.json", "vendored"), entry(".agents/hooks.json", "vendored")):
            with self.assertRaises(t.TemplateError):
                t.apply_entries("{not json", e, t.render(e, self.p))
        with self.assertRaises(t.TemplateError):
            t.apply_entries(json.dumps({"hooks": []}), entry(".claude/settings.json", "vendored"), "{}")


class LockTests(unittest.TestCase):
    def test_lock_hashes_what_countersign_owns(self) -> None:
        p = project()
        items = [(e, t.render(e, p)) for e in t.selected(p)]
        version, rows = t.parse_lock(t.build_lock("0.1.0", items))
        self.assertEqual(version, "0.1.0")
        self.assertNotIn(("CLAUDE.md", None), rows, "seeded files are not locked")
        row = rows[("AGENTS.md", "core-rules")]
        self.assertEqual(row.sha256, t.sha256(t.render(entry("AGENTS.md"), p)))
        self.assertEqual(rows[(".github/workflows/adr-accept.yml", None)].kind, t.MANAGED)
        self.assertEqual(t.build_lock("0.1.0", items), t.build_lock("0.1.0", list(reversed(items))), "stable order")

    def test_owned_content_detects_drift(self) -> None:
        p = project()
        e = entry("AGENTS.md")
        body = t.render(e, p)
        text = t.apply_block("# Mine\n", e, body, p)
        self.assertEqual(t.sha256(t.owned(text, e)), t.sha256(body))
        self.assertNotEqual(t.sha256(t.owned(text.replace("## 1.", "## One."), e)), t.sha256(body))
        self.assertIsNone(t.owned(None, e))

    def test_invalid_locks(self) -> None:
        for text in ("{", json.dumps({"lock_version": 9, "countersign": "x", "files": []}), json.dumps({"lock_version": 1})):
            with self.assertRaises(t.TemplateError):
                t.parse_lock(text)


if __name__ == "__main__":
    unittest.main()
