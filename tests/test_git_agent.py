import unittest

from countersign import git_agent


class BuildCommandTests(unittest.TestCase):
    def test_disables_every_signing_path_and_signs_off_commits(self) -> None:
        cmd = git_agent.build_command("commit", ["-m", "x"], "bot[bot]", "1+bot[bot]@example.com")
        self.assertEqual(cmd[0], "git")
        for setting in (
            "user.name=bot[bot]",
            "user.email=1+bot[bot]@example.com",
            "user.signingkey=",
            "commit.gpgsign=false",
            "tag.gpgsign=false",
            "gpg.program=false",
            "gpg.ssh.program=false",
            "gpg.x509.program=false",
        ):
            self.assertIn(setting, cmd)
        self.assertEqual(cmd[-4:], ["commit", "-s", "-m", "x"])

    def test_no_signoff_on_sequencer_control_or_non_signoff_subcommands(self) -> None:
        self.assertNotIn("-s", git_agent.build_command("cherry-pick", ["--continue"], "n", "e"))
        self.assertNotIn("-s", git_agent.build_command("rebase", ["origin/main"], "n", "e"))

    def test_rejects_non_commit_subcommands_with_usage_exit(self) -> None:
        import contextlib
        import io

        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(git_agent.run(["push"]), 2)
        self.assertIn("git agent-push", err.getvalue())


if __name__ == "__main__":
    unittest.main()
