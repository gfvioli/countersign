import json
import tempfile
import unittest
from pathlib import Path

from workflow import cmd_antigravity_hook, evaluate_tool_call


class WorkflowGuardTests(unittest.TestCase):
    def test_blocks_human_commit_and_signing_but_allows_git_agent_commit(self) -> None:
        for cmd in (
            'git commit -s -m "feat: x"',
            'git -C ~/code/mine/foo commit -m "feat: x"',
            'git tag -s v0.1.0 -m "release"',
            "ssh-keygen -Y sign -f key -n git file",
        ):
            hits = evaluate_tool_call("run_command", {"CommandLine": cmd})
            self.assertTrue(any(h.rule_id == "no-human-commit-or-sign" for h in hits), cmd)

        for allowed in (
            'git agent-commit -m "feat(core): add foo"',
            'git -C ~/code/mine/foo agent-commit -m "docs: update status"',
        ):
            hits = evaluate_tool_call("run_command", {"CommandLine": allowed})
            self.assertEqual(hits, [], f"unexpected block for: {allowed} -> {hits}")

    def test_blocks_pr_merge_commands(self) -> None:
        for cmd in (
            "gh pr merge 42 --squash",
            "GH_TOKEN=$(~/.local/bin/gh-app-token) gh pr merge 42",
            "git status && gh pr merge 12",
            "gh api repos/gfvioli/foo/pulls/12/merge -X PUT",
        ):
            hits = evaluate_tool_call("run_command", {"CommandLine": cmd})
            self.assertTrue(any(h.rule_id == "no-pr-merge" for h in hits), cmd)

    def test_allows_pr_create_and_prose_agent_commits(self) -> None:
        for cmd in (
            'GH_TOKEN=$(~/.local/bin/gh-app-token) gh pr create --title "feat: x" --body-file /tmp/pr.md',
            'git agent-commit -m "docs: explain why gh pr merge is human-only"',
            "gh pr list --json number,mergeable",
        ):
            hits = evaluate_tool_call("run_command", {"CommandLine": cmd})
            self.assertEqual(hits, [], f"unexpected block for: {cmd} -> {hits}")

    def test_blocks_raw_git_push_and_main_push_but_allows_git_agent_push(self) -> None:
        hits_main = evaluate_tool_call("Bash", {"command": "git push origin main"})
        self.assertTrue(any(h.rule_id == "no-direct-main-push" for h in hits_main))

        hits_agent_main = evaluate_tool_call("Bash", {"command": "git agent-push origin main"})
        self.assertTrue(any(h.rule_id == "no-direct-main-push" for h in hits_agent_main))

        hits_raw_branch = evaluate_tool_call("Bash", {"command": "git push -u origin feat/audit-log"})
        self.assertTrue(any(h.rule_id == "no-unsigned-agent-push" for h in hits_raw_branch))

        self.assertEqual(
            evaluate_tool_call("Bash", {"command": "git agent-push"}),
            [],
        )
        self.assertEqual(
            evaluate_tool_call("Bash", {"command": "git agent-push --force-with-lease"}),
            [],
        )

    def test_blocks_publish_ci_cancel_and_no_verify(self) -> None:
        for cmd, expected in (
            ("cargo publish --allow-dirty", "no-package-publish"),
            ("uv publish", "no-package-publish"),
            ("gh release create v0.1.0", "no-package-publish"),
            ("gh run cancel 12345", "no-ci-cancel"),
            ("git agent-commit --no-verify -m 'chore: wip'", "no-hook-bypass"),
        ):
            hits = evaluate_tool_call("bash", {"command": cmd})
            self.assertTrue(any(h.rule_id == expected for h in hits), cmd)

    def test_blocks_ssh_and_secret_dirs_and_raw_token_dump(self) -> None:
        self.assertTrue(
            evaluate_tool_call("read_file", {"Path": "/home/gfvioli/.config/gfvioli-piagent/key.pem"}),
        )
        self.assertTrue(
            evaluate_tool_call("read_file", {"Path": "/home/gfvioli/.ssh/id_ed25519_signing"}),
        )
        self.assertTrue(
            evaluate_tool_call("bash", {"command": "cat ~/.ssh/id_ed25519_signing"}),
        )
        self.assertTrue(
            evaluate_tool_call("bash", {"command": "ls -la ~/.config/gfvioli-piagent"}),
        )
        self.assertTrue(
            evaluate_tool_call("bash", {"command": "echo $(~/.local/bin/gh-app-token)"}),
        )

    def test_blocks_manual_adr_acceptance_but_allows_proposed_and_amendments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adr_dir = Path(tmp) / "docs" / "adr"
            adr_dir.mkdir(parents=True)
            adr = adr_dir / "0001-sample.md"

            hits = evaluate_tool_call(
                "write_file",
                {
                    "Path": str(adr),
                    "Content": "# 0001. Sample\n\n- **Status:** Accepted\n",
                },
            )
            self.assertTrue(any(h.rule_id == "no-adr-manual-accept" for h in hits))

            hits = evaluate_tool_call(
                "write_file",
                {
                    "Path": str(adr),
                    "Content": "# 0001. Sample\n\n- **Status:** Proposed\n",
                },
            )
            self.assertEqual(hits, [])

            adr.write_text("# 0001. Sample\n\n- **Status:** Accepted (2026-12-20, gfvioli; #1)\n")
            hits = evaluate_tool_call(
                "write_file",
                {
                    "Path": str(adr),
                    "Content": (
                        "# 0001. Sample\n\n"
                        "- **Status:** Accepted (2026-12-20, gfvioli; #1)\n\n"
                        "## Amendment (2026-12-21, Proposed): clarify edge case\n"
                    ),
                },
            )
            self.assertEqual(hits, [])

    def test_antigravity_hook_fails_closed_on_bad_json(self) -> None:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_antigravity_hook("{not-valid-json")
        self.assertEqual(rc, 0)
        decision = json.loads(buf.getvalue())
        self.assertEqual(decision["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
