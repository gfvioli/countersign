"""CI policy check (design 0004 R1, R3, R4, R12) on commit objects shaped like
`GET /repos/{o}/{r}/pulls/{n}/commits` responses."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from countersign import policy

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


class MainTests(unittest.TestCase):
    """The Actions entry point with a fake event, base policy and API."""

    def test_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp, "event.json")
            event.write_text(json.dumps({"pull_request": {"number": 7, "title": "feat: x", "commits": 1}}))
            base = Path(tmp, "base.toml")
            base.write_text('countersign = "0.1.0"\n[agents]\naccepted_bots = ["alice-agent[bot]"]\n')
            summary = Path(tmp, "summary.md")
            env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_REPOSITORY": "acme/widgets", "GITHUB_TOKEN": "t",
                   "GITHUB_STEP_SUMMARY": str(summary)}
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(policy, "fetch_commits", return_value=[commit(BOT, WEB)]) as fetch, \
                    mock.patch.object(policy, "files_from_git", return_value=["src/x.py"]), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(policy.main(["--base-policy", str(base)]), 0)
                fetch.assert_called_once_with("acme/widgets", 7, "t")
                self.assertIn("agent commit", summary.read_text())
                # Without the base policy, no bot is accepted: a PR cannot vouch for its own agent.
                self.assertEqual(policy.main([]), 1)

    def test_environment_errors_exit_2(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(policy.main([]), 2)


if __name__ == "__main__":
    unittest.main()
