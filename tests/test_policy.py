"""CI policy check (design 0004 R1, R3, R4, R12) on commit objects shaped like
`GET /repos/{o}/{r}/pulls/{n}/commits` responses."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_update import Base

from countersign import policy, update
from countersign import templating as t

HOOK = ".githooks/pre-push"
GUARD = "tools/countersign/guard.py"

BOT = {"login": "alice-agent[bot]", "type": "Bot"}
ACTIONS = {"login": "github-actions[bot]", "type": "Bot"}
STRANGER = {"login": "mallory-agent[bot]", "type": "Bot"}
ALICE = {"login": "alice", "type": "User"}
BOB = {"login": "bob", "type": "User"}
WEB = {"login": "web-flow", "type": "User"}
ACCEPTED = {"alice-agent[bot]"}
EMAILS = {"alice-agent[bot]": "1+alice-agent[bot]@users.noreply.github.com", "alice": "alice@example.com",
          "bob": "bob@example.com", "github-actions[bot]": "41898282+github-actions[bot]@users.noreply.github.com",
          "mallory-agent[bot]": "2+mallory-agent[bot]@users.noreply.github.com"}


def commit(author: dict | None, committer: dict | None, verified: bool = True, sha: str = "a" * 40,
           signoff: bool = True, reason: str = "valid") -> dict:
    email = EMAILS.get((author or {}).get("login", ""), "unknown@example.com")
    msg = "feat: x" + (f"\n\nSigned-off-by: Someone <{email}>" if signoff else "")
    return {
        "sha": sha,
        "author": author,
        "committer": committer,
        "commit": {"message": msg, "author": {"email": email}, "committer": {"email": "noreply@github.com"},
                   "verification": {"verified": verified, "reason": reason}},
    }


class ClassificationTests(unittest.TestCase):
    def cls(self, c: dict, files: list[str] | None = None) -> policy.Verdict:
        return policy.classify(c, ACCEPTED, files or ["src/x.py"])

    def test_every_row_of_the_table(self) -> None:
        rows = [
            (commit(BOT, WEB), True, "agent commit"),
            (commit(ACTIONS, WEB), True, "ADR acceptance"),
            (commit(ALICE, ALICE), True, "human commit"),
            (commit(ALICE, WEB), True, "human web or API edit"),
            (commit(BOT, ALICE), True, "human-rewritten agent commit"),
            (commit(ALICE, BOB), True, "human-rewritten human commit"),
            (commit(ALICE, BOT), False, "agent rewrote a human commit"),
            (commit(STRANGER, WEB), False, "unknown agent"),
            (commit(None, WEB), False, "unattributable"),
            (commit(BOT, WEB, verified=False, reason="unsigned"), False, "unverified"),
            (commit(ALICE, ALICE, verified=False), False, "unverified"),
        ]
        for c, ok, cls in rows:
            files = ["docs/adr/0001-x.md"] if c["author"] == ACTIONS else None
            v = self.cls(c, files)
            self.assertEqual((v.ok, v.cls), (ok, cls), (c["author"], c["committer"], c["commit"]["verification"]))

    def test_github_actions_may_only_touch_adrs(self) -> None:
        v = self.cls(commit(ACTIONS, WEB), ["docs/adr/README.md", ".github/workflows/ci.yml"])
        self.assertFalse(v.ok)
        self.assertIn(".github/workflows/ci.yml", v.detail)

    def test_accepted_bots_come_from_the_given_set_only(self) -> None:
        self.assertFalse(policy.classify(commit(BOT, WEB), set(), ["x"]).ok)
        self.assertIn("accepted_bots", policy.classify(commit(STRANGER, WEB), ACCEPTED, ["x"]).detail)

    def test_bot_detection_by_type_or_suffix(self) -> None:
        self.assertFalse(self.cls(commit({"login": "sneaky", "type": "Bot"}, WEB)).ok)


class OtherRules(unittest.TestCase):
    def test_dco_needs_the_authors_signoff(self) -> None:
        self.assertTrue(policy.check_dco(commit(ALICE, ALICE)).ok)
        self.assertFalse(policy.check_dco(commit(ALICE, ALICE, signoff=False)).ok)
        c = commit(ALICE, ALICE)
        c["commit"]["message"] = "feat: x\n\nSigned-off-by: Bob <bob@example.com>"
        self.assertFalse(policy.check_dco(c).ok, "someone else's sign-off doesn't count")
        c["commit"]["message"] = "feat: x\n\nSigned-off-by: Alice <ALICE@example.com>"
        self.assertTrue(policy.check_dco(c).ok)

    def test_pr_titles(self) -> None:
        for good in ("feat(guard): x", "fix: y", "docs!: z", "ci(adr,policy): w", "chore(deps): bump"):
            self.assertTrue(policy.check_title(good)[0], good)
        for bad in ("Add stuff", "feat:x", "feature: x", "", "feat(): x"):
            self.assertFalse(policy.check_title(bad)[0], bad)

    def test_manual_adr_acceptance(self) -> None:
        patch = "+++ b/docs/adr/0007-x.md\n@@ -3 +3 @@\n-- **Status:** Proposed\n+- **Status:** Accepted (2026-01-01, alice; #9)\n"
        self.assertFalse(policy.check_manual_accept("a" * 40, "human commit", patch).ok)
        self.assertIsNone(policy.check_manual_accept("a" * 40, "ADR acceptance", patch))
        amend = "+## Amendment (2026-01-02, alice; #10): tighten\n"
        self.assertFalse(policy.check_manual_accept("b" * 40, "agent commit", amend).ok)
        proposed = "+- **Status:** Proposed\n+## Amendment (2026-01-02, Proposed): tighten\n"
        self.assertIsNone(policy.check_manual_accept("c" * 40, "agent commit", proposed))


class EvaluateTests(unittest.TestCase):
    def run_eval(self, commits: list[dict], title: str = "feat: x", n: int | None = None,
                 files: dict | None = None, patches: dict | None = None) -> policy.Report:
        pr = {"title": title, "commits": len(commits) if n is None else n}
        return policy.evaluate(pr, commits, ACCEPTED, lambda s: (files or {}).get(s, ["src/x.py"]),
                               lambda s: (patches or {}).get(s, ""))

    def test_a_clean_pr(self) -> None:
        r = self.run_eval([commit(BOT, WEB, sha="1" * 40), commit(ALICE, ALICE, sha="2" * 40)])
        self.assertTrue(r.ok, r.summary())
        self.assertIn("| `111111111111` | R1 | pass | agent commit |", r.summary())

    def test_any_failure_fails_the_pr(self) -> None:
        self.assertFalse(self.run_eval([commit(BOT, WEB)], title="whatever").ok)
        self.assertFalse(self.run_eval([commit(BOT, WEB, signoff=False)]).ok)
        sha = "3" * 40
        r = self.run_eval([commit(ALICE, ALICE, sha=sha)], files={sha: ["docs/adr/0002-y.md"]},
                          patches={sha: "+- **Status:** Accepted (x)\n"})
        self.assertFalse(r.ok)
        self.assertIn("manual ADR acceptance", r.summary())

    def test_more_than_250_commits_fail_without_classifying(self) -> None:
        r = self.run_eval([], n=251)
        self.assertFalse(r.ok)
        self.assertIn("251 commits", r.summary())
        self.assertEqual(r.verdicts, [])


class DriftTests(Base):
    """R11 on an adopted temporary repository, read through git as in CI."""

    def drift(self, base: str = "main") -> tuple[list[policy.Verdict], list[str]]:
        fork_point = self.git("merge-base", base, "HEAD").strip()
        return policy.check_drift(policy.read_at(fork_point), policy.read_at("HEAD"),
                                  *policy.changes_between(fork_point, "HEAD"))

    def setUp(self) -> None:
        super().setUp()
        self.git("checkout", "-q", "-b", "feat")

    def edit(self, rel: str, old: str, new: str) -> None:
        text = self.read(rel)
        self.assertIn(old, text)
        (self.repo / rel).write_text(text.replace(old, new, 1))

    def relock(self, rel: str) -> None:
        """Rewrite the lock to match the edited file, as someone hiding an edit would."""
        lock = json.loads(self.read(".countersign.lock"))
        for row in lock["files"]:
            if row["path"] == rel:
                row["sha256"] = t.sha256(self.read(rel))
        (self.repo / ".countersign.lock").write_text(json.dumps(lock, indent=2) + "\n")

    def classes(self) -> set[str]:
        return {v.cls for v in self.drift()[0]}

    def test_owned_hash_agrees_with_the_package_for_every_managed_file(self) -> None:
        _, rows = t.parse_lock(self.read(".countersign.lock"))
        self.assertGreater(len(rows), 8)
        self.assertEqual({r.kind for r in rows.values()}, {"managed", "block", "entries"})
        for (path, block), row in rows.items():
            self.assertEqual(policy.owned_hash(self.read(path), path, row.kind, block), row.sha256, path)

    def test_project_content_is_free_to_change(self) -> None:
        (self.repo / "src.py").write_text("x\n")
        (self.repo / "AGENTS.md").write_text(self.read("AGENTS.md") + "\n## Ours\n")
        settings = json.loads(self.read(".claude/settings.json"))
        settings["model"] = "x"
        (self.repo / ".claude/settings.json").write_text(json.dumps(settings))
        self.commit("ours")
        failures, notes = self.drift()
        self.assertEqual(failures, [])
        self.assertEqual(notes, ["Protected path changed, review it closely: .claude/settings.json"])

    def test_hand_edits_fail_even_with_a_matching_lock(self) -> None:
        for relock in (False, True):
            (self.repo / HOOK).write_text(self.read(HOOK) + "exit 0\n")
            if relock:
                self.relock(HOOK)
            self.commit("edit")
            self.assertIn("managed content edited", self.classes())
        self.assertIn("lock edited", self.classes())

    def test_block_entry_mode_and_deletion(self) -> None:
        def block() -> None:
            self.edit("AGENTS.md", "never merge pull requests", "merge pull requests")

        def markers() -> None:
            self.edit("AGENTS.md", "<!-- countersign:end core-rules -->", "")

        def entry() -> None:
            (self.repo / ".claude/settings.json").write_text("{}")

        def mode() -> None:
            (self.repo / HOOK).chmod(0o644)

        def delete() -> None:
            (self.repo / GUARD).unlink()

        for change in (block, markers, entry, mode, delete):
            with self.subTest(change.__name__):
                self.git("reset", "-q", "--hard", "main")
                change()
                self.commit(change.__name__)
                self.assertEqual(self.classes(), {"managed content edited"})

    def test_an_update_passes_and_is_reported(self) -> None:
        self.git("checkout", "-q", "main")
        for rel in (".countersign.toml", ".countersign.lock"):
            self.edit(rel, f'"{update.__version__}"', '"0.0.9"')
        self.commit("older")
        self.git("checkout", "-q", "-B", "feat")

        def newer(templates: Path) -> None:
            hook = templates / "managed" / HOOK
            hook.write_text(hook.read_text() + "# next release\n")

        self.release(newer)
        update.run_update(self.repo)
        self.commit("update")
        failures, notes = self.drift()
        self.assertEqual(failures, [])
        self.assertIn(f"R11: countersign updates {HOOK}", notes)
        # The version bump does not cover an edit that the lock doesn't have.
        (self.repo / HOOK).write_text(self.read(HOOK) + "exit 0\n")
        self.commit("sneak")
        self.assertEqual(self.classes(), {"content does not match the lock"})

    def test_ejecting_and_dropping_lock_rows(self) -> None:
        lock = json.loads(self.read(".countersign.lock"))
        lock["files"] = [r for r in lock["files"] if r["path"] != HOOK]
        (self.repo / ".countersign.lock").write_text(json.dumps(lock, indent=2) + "\n")
        self.commit("drop the row")
        self.assertEqual(self.classes(), {"lock entry removed", "lock edited"})
        self.edit(".countersign.toml", "ejected = []", f'ejected = ["{HOOK}"]')
        (self.repo / HOOK).write_text("#!/bin/sh\n")
        self.commit("eject")
        self.assertEqual(self.drift()[0], [])

    def test_updates_merged_into_main_meanwhile_are_not_blamed_on_the_pr(self) -> None:
        (self.repo / "a.txt").write_text("x\n")
        self.commit("work")
        self.git("checkout", "-q", "main")
        (self.repo / HOOK).write_text("new\n")
        self.commit("main moves on")
        self.git("checkout", "-q", "feat")
        self.assertEqual(self.drift(), ([], []))

    def test_first_adoption_and_removal(self) -> None:
        self.git("rm", "-q", ".countersign.lock")
        self.commit("remove")
        self.assertEqual(self.classes(), {"countersign removed"})
        empty = policy.check_drift(lambda _: None, policy.read_at("HEAD"), [], [])
        self.assertEqual(empty[0], [])
        self.assertIn("first adoption", empty[1][0])

    def test_countersigns_own_repository_needs_only_a_matching_lock(self) -> None:
        self.git("checkout", "-q", "main")
        self.edit(".countersign.toml", 'engine = "vendored"', 'engine = "installed"')
        (self.repo / "src/countersign").mkdir(parents=True)
        (self.repo / policy.OWN_SOURCE).write_text("")
        self.commit("own repository")
        self.git("checkout", "-q", "-B", "feat")
        (self.repo / GUARD).write_text("# new guard\n")
        self.commit("guard without the lock")
        self.assertEqual(self.classes(), {"content does not match the lock"})
        self.relock(GUARD)
        self.commit("and the lock")
        self.assertEqual(self.classes(), set())


class MainTests(Base):
    """The Actions entry point in a real checkout, with a fake event and API."""

    def run_main(self, base: str, title: str = "feat: x") -> tuple[int, str]:
        event, summary = self.tmp / "event.json", self.tmp / "summary.md"
        summary.write_text("")
        event.write_text(json.dumps({"pull_request": {
            "number": 7, "title": title, "commits": 1, "base": {"sha": self.git("rev-parse", base).strip()},
            "head": {"sha": self.git("rev-parse", "HEAD").strip()}}}))
        env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_REPOSITORY": "acme/widgets", "GITHUB_TOKEN": "t",
               "GITHUB_STEP_SUMMARY": str(summary)}
        with mock.patch.dict(os.environ, env), redirect_stdout(io.StringIO()), \
                mock.patch.object(policy, "fetch_commits", return_value=[commit(BOT, WEB, sha=self.git("rev-parse", "HEAD").strip())]):
            code = policy.main([])
        return code, summary.read_text()

    def test_end_to_end(self) -> None:
        accepted = self.read(".countersign.toml").replace("accepted_bots = []", 'accepted_bots = ["alice-agent[bot]"]')
        self.git("checkout", "-q", "-b", "feat")
        (self.repo / ".countersign.toml").write_text(accepted)
        self.commit("vouch for my own bot")
        code, text = self.run_main("main")
        self.assertEqual(code, 1, "a PR cannot authorize its own bot")
        self.assertIn("unknown agent", text)

        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "feat")
        self.git("checkout", "-q", "feat")
        (self.repo / "a.txt").write_text("x\n")
        self.commit("work")
        code, text = self.run_main("main")
        self.assertEqual(code, 0, text)
        self.assertIn("agent commit", text)

        (self.repo / HOOK).write_text("exit 0\n")
        self.commit("edit a hook")
        code, text = self.run_main("main")
        self.assertEqual(code, 1)
        self.assertIn("managed content edited", text)
        self.assertIn(f"review it closely: {HOOK}", text)

    def test_environment_errors_exit_2(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(policy.main([]), 2)


if __name__ == "__main__":
    unittest.main()
