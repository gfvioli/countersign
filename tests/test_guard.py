"""Tests for the countersign guard (design 0004). Fixtures are neutral: `acme/widgets`,
`example-agent[bot]`, user `alice`."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

from countersign import guard
from countersign.guard import build_context, cmd_antigravity_hook, evaluate_tool_call

ROOT = Path(__file__).resolve().parents[1]
AGENT_GH = "GH_TOKEN=$(countersign token) gh"
LEGACY_GH = "GH_TOKEN=$(~/.local/bin/gh-app-token) gh"


class GuardTestCase(unittest.TestCase):
    """A scratch home and repository, so results never depend on the developer's machine."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home" / "alice"
        self.home.mkdir(parents=True)
        self.repo = self.home / "code" / "widgets"
        (self.repo / ".git").mkdir(parents=True)
        self.ctx = build_context(cwd=str(self.repo), home=str(self.home))

    def rebuild(self) -> None:
        self.ctx = build_context(cwd=str(self.repo), home=str(self.home))

    def hits(self, tool: str, args: dict) -> list[guard.Violation]:
        return evaluate_tool_call(tool, args, self.ctx)

    def sh(self, cmd: str) -> set[str]:
        return {h.rule_id for h in self.hits("bash", {"command": cmd})}

    def assertBlocked(self, cmd: str, rule: str) -> None:  # noqa: N802
        self.assertIn(rule, self.sh(cmd), cmd)

    def assertAllowed(self, cmd: str) -> None:  # noqa: N802
        self.assertEqual(self.hits("bash", {"command": cmd}), [], cmd)


class CommitAndPushRules(GuardTestCase):
    def test_blocks_human_commit_and_signing_but_allows_git_agent(self) -> None:
        for cmd in (
            'git commit -s -m "feat: x"',
            'git -C ~/code/widgets commit -m "feat: x"',
            'git tag -s v0.1.0 -m "release"',
            "ssh-keygen -Y sign -f key -n git file",
            "git rebase origin/main",
            "git rebase --continue",
            "git -C ../x rebase -i HEAD~3",
            "git cherry-pick abc123",
            "git revert --no-edit HEAD",
            "git merge feat/x",
            "git am < fix.patch",
            "git pull",
            "git pull --rebase origin main",
            "git checkout main && git pull",
            "git tag -a v1 -m release",
            "timeout 60 git commit -m x",
            "FOO=1 git cherry-pick x",
        ):
            self.assertBlocked(cmd, "no-human-commit-or-sign")
        for cmd in (
            'git agent-commit -m "feat(core): add foo"',
            "git agent rebase origin/main",
            "git -C ../x agent cherry-pick abc123",
            "git agent merge --no-ff feat/x",
            "git agent am < fix.patch",
            "git pull --ff-only",
            "git merge --ff-only origin/main",
            "git merge-base HEAD origin/main",
            "git commit-tree -h",
            "git tag --list",
            "git log --format=%G? origin/main..HEAD",
        ):
            self.assertAllowed(cmd)

    def test_push_rules(self) -> None:
        for cmd in ("git push origin main", "git push origin HEAD:main", "git push --force origin +main",
                    "git push origin refs/heads/master", "git agent-push origin main"):
            self.assertBlocked(cmd, "no-direct-main-push")
        self.assertBlocked("git push -u origin feat/x", "no-unsigned-agent-push")
        for cmd in ("git agent-push", "git agent-push --force-with-lease", "git agent-push --base main",
                    "git agent-push origin feat/remaster"):
            self.assertAllowed(cmd)

    def test_hook_bypass(self) -> None:
        for cmd in ("git agent commit --no-verify -m 'chore: x'", "git config --unset core.hooksPath",
                    'git config core.hooksPath ""'):
            self.assertBlocked(cmd, "no-hook-bypass")
        self.assertAllowed('git agent commit -m "docs: never use --no-verify"')


class MaskingTests(GuardTestCase):
    def test_quoted_prose_and_heredoc_bodies_are_not_commands(self) -> None:
        for cmd in (
            'grep -rn "signingkey\\|git push" docs',
            "rg 'git commit|git rebase|gh pr merge' AGENTS.md",
            'git agent commit -m "docs: explain why git push, gh auth token and gh pr merge are blocked"',
            "cat > /tmp/pr.md <<'EOF'\nAgents never run `git commit` or `gh pr review --approve`.\nEOF",
            "cat > /tmp/pr.md <<EOF\nUse git rebase via git agent.\nEOF\nls",
        ):
            self.assertAllowed(cmd)

    def test_executed_nested_shell_code_is_still_checked(self) -> None:
        for cmd, rule in (
            ('bash -c "git commit -m x"', "no-human-commit-or-sign"),
            ("sh -lc 'cd repo && git push origin feat/x'", "no-unsigned-agent-push"),
            ('eval "git rebase main"', "no-human-commit-or-sign"),
            ('echo "$(git commit -m x)"', "no-human-commit-or-sign"),
            (f'echo "`{AGENT_GH} pr merge 3`"', "no-pr-merge"),
            ("bash <<'EOF'\ngit cherry-pick abc\nEOF", "no-human-commit-or-sign"),
            ("cat <<EOF | sh\ngit push origin main\nEOF", "no-direct-main-push"),
            (f"cat > x <<EOF\n$({AGENT_GH} run cancel 1)\nEOF", "no-ci-cancel"),
            ("bash -c 'sh -c \"git revert HEAD\"'", "no-human-commit-or-sign"),
        ):
            self.assertBlocked(cmd, rule)

    def test_unknown_shell_argument_shape_is_still_checked(self) -> None:
        ids = {h.rule_id for h in self.hits("shell", {"argv": ["git rebase main"], "opts": {"x": "git push"}})}
        self.assertIn("no-human-commit-or-sign", ids)
        self.assertIn("no-unsigned-agent-push", ids)


class GhRules(GuardTestCase):
    """R16 (never the human's `gh` login) and R19 (agents never approve)."""

    def test_gh_needs_the_agent_token(self) -> None:
        for cmd in (
            "gh pr list",
            "gh api repos/acme/widgets",
            "git status && gh issue view 3",
            "x=$(gh pr view 3 --json title)",
            "GH_TOKEN=ghs_rawtoken gh pr list",
            "FOO=1 gh pr list",
            "export GH_TOKEN=$(countersign token); gh pr list",
        ):
            self.assertBlocked(cmd, "no-gh-as-human")
        for cmd in (
            f"{AGENT_GH} pr list --json number,mergeable",
            'GH_TOKEN="$(countersign token)" gh pr create --title "feat: x" --body-file /tmp/pr.md',
            "GH_TOKEN=$(countersign token --repo acme/widgets) gh api repos/acme/widgets",
            "GITHUB_TOKEN=$(countersign token) gh pr view 3",
            "countersign exec -- gh pr list",
            "countersign exec --repo acme/widgets -- gh issue comment 3 --body-file /tmp/c.md",
            "gh --version",
            "command -v gh",
            "GH_TOKEN=$(countersign token) python3 tools/board.py",
        ):
            self.assertAllowed(cmd)

    def test_gh_login_and_secret_management_always_blocked(self) -> None:
        for sub in ("auth token", "auth status --show-token", "auth login", "auth logout", "auth refresh",
                    "auth setup-git", "secret set X", "variable list", "ssh-key add k.pub"):
            self.assertBlocked(f"{AGENT_GH} {sub}", "no-gh-as-human")
            self.assertBlocked(f"countersign exec -- gh {sub}", "no-gh-as-human")
        self.assertAllowed(f"{AGENT_GH} auth status")

    def test_raw_tokens_are_never_printed(self) -> None:
        for cmd in ("countersign token", "echo $(countersign token)", "countersign token --repo acme/widgets",
                    "echo $(~/.local/bin/gh-app-token)", "cat ~/.local/bin/gh-app-token",
                    # The retired helper, even in its former inline form (#41).
                    f"{LEGACY_GH} pr create --title x --body-file /tmp/pr.md",
                    'GH_TOKEN="$(~/.local/bin/gh-app-token)" gh pr list'):
            self.assertBlocked(cmd, "no-secret-key-access")

    def test_merge_and_approve_blocked_even_with_agent_token(self) -> None:
        for cmd in (f"{AGENT_GH} pr merge 42 --squash", "countersign exec -- gh pr merge 12",
                    f"{AGENT_GH} api repos/acme/widgets/pulls/12/merge -X PUT",
                    f"{AGENT_GH} api graphql -f query='mutation {{ mergePullRequest(input: {{}}) {{ x }} }}'"):
            self.assertBlocked(cmd, "no-pr-merge")
        for cmd in (
            f"{AGENT_GH} pr review 12 --approve",
            f"{AGENT_GH} pr review 12 -a -b lgtm",
            "countersign exec -- gh pr review --approve 12",
            f"{AGENT_GH} api repos/acme/widgets/pulls/12/reviews -f event=APPROVE",
            f"{AGENT_GH} api graphql -f query='mutation {{ addPullRequestReview(input: {{event: APPROVE}}) {{ x }} }}'",
        ):
            self.assertBlocked(cmd, "no-pr-approve")
        for cmd in (f"{AGENT_GH} pr review 12 --comment -b 'nit'",
                    f"{AGENT_GH} pr review 12 --request-changes -b 'see inline'",
                    f"{AGENT_GH} api repos/acme/widgets/pulls/12/reviews"):
            self.assertAllowed(cmd)

    def test_publish_and_ci_cancel(self) -> None:
        for cmd, rule in (("cargo publish --allow-dirty", "no-package-publish"), ("uv publish", "no-package-publish"),
                          (f"{AGENT_GH} release create v0.1.0", "no-package-publish"),
                          (f"{AGENT_GH} run cancel 12345", "no-ci-cancel")):
            self.assertBlocked(cmd, rule)


class HumanOnlyCommands(GuardTestCase):
    def test_human_only_countersign_commands(self) -> None:
        for cmd in (
            "countersign identity add agent example-agent --owner acme",
            "countersign identity add human",
            "countersign identity scope add example-agent acme/*",
            "countersign identity grant example-agent acme/widgets",
            "countersign identity rotate-key example-agent",
            "countersign identity remove example-agent",
            "countersign identity import",
            "countersign override no-pr-merge --for 30m --reason x",
            "countersign presence check",
            "countersign protect",
            "countersign protect --apply",
            "countersign update --from-source",
            "countersign update --open-pr --as-human",
            "countersign update --as-human --force --open-pr",
            "countersign eject scripts/install-hooks.sh",
            "countersign init",
        ):
            self.assertBlocked(cmd, "human-only-command")
        for cmd in ("countersign identity list", "countersign protect --plan", "countersign override list",
                    "countersign override revoke abc", "countersign doctor --json", "countersign status",
                    "countersign update --open-pr", "countersign --version", "countersign guard rules"):
            self.assertAllowed(cmd)

    def test_reinstalling_countersign_is_guard_tampering(self) -> None:
        for cmd in ("uv tool install git+https://github.com/acme/countersign", "uv tool upgrade countersign",
                    "uv tool install --reinstall --force countersign", "uv tool uninstall countersign",
                    "uv tool upgrade --all", "pipx install countersign"):
            self.assertBlocked(cmd, "no-guard-tampering")
        self.assertAllowed("uv tool install ruff")


class SecretPaths(GuardTestCase):
    """R15: the fixed credential roots, plus paths configuration adds."""

    def test_fixed_roots_are_protected_for_every_tool_shape(self) -> None:
        h = str(self.home)
        for path in (
            f"{h}/.ssh/id_ed25519_signing",
            "~/.ssh/config",
            f"{h}/.config/countersign/credentials/example-agent/private-key.pem",
            "~/.config/countersign/credentials/human/allowed_signers",
            f"{h}/.cache/countersign/tokens/example-agent/acme__widgets",
            "~/.config/gh/hosts.yml",
            "~/.git-credentials",
        ):
            self.assertTrue(self.hits("read", {"path": path}), path)
            self.assertTrue(self.hits("write", {"path": path, "content": "x"}), path)
        for cmd in ("cat ~/.ssh/id_ed25519", 'cat "$HOME/.ssh/id_ed25519_signing"', "ls ${HOME}/.config/gh",
                    "cat /home/bob/.ssh/id_rsa", f"cat {h}/.git-credentials",
                    "ls -la ~/.config/countersign/credentials", "cat ~/.cache/countersign/tokens/x/y"):
            self.assertBlocked(cmd, "no-secret-key-access")

    def test_non_path_arguments_are_scanned_but_written_content_is_not(self) -> None:
        self.assertTrue(self.hits("grep", {"pattern": "BEGIN", "glob": "~/.ssh/*"}))
        self.assertTrue(self.hits("find", {"search": "/home/bob/.config/gh/hosts.yml"}))
        self.assertEqual(
            self.hits("write", {"path": str(self.repo / "docs/setup.md"),
                                "content": "Keys live in ~/.ssh/ and ~/.config/countersign/credentials/."}),
            [],
        )

    def test_neighbours_are_not_protected(self) -> None:
        for path in ("~/.config/git/config", "~/.config/ghostty/config", "~/.config/countersign/config.toml",
                     "~/.sshrc-notes", "~/.cache/countersign/other"):
            self.assertEqual(self.hits("read", {"path": path}), [], path)
        self.assertAllowed("cat ~/.config/countersign/config.toml")

    def test_legacy_app_dirs_from_git_config_are_protected(self) -> None:
        legacy = self.home / ".config" / "acme-agent-app"
        subprocess.run(["git", "config", "--file", str(self.home / ".gitconfig"), "agent.acme.appdir",
                        "~/.config/acme-agent-app"], check=True)
        self.assertAllowed("ls ~/.config/acme-agent-app")
        self.rebuild()
        self.assertIn(str(legacy), self.ctx.secret_paths)
        self.assertBlocked("ls ~/.config/acme-agent-app", "no-secret-key-access")
        self.assertBlocked("cat $HOME/.config/acme-agent-app/private-key.pem", "no-secret-key-access")
        self.assertTrue(self.hits("read", {"path": f"{legacy}/app-id"}))

    def test_configuration_only_adds_protection(self) -> None:
        cfg = self.home / ".config" / "countersign" / "config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('[guard]\nextra_protected_paths = ["~/.config/old-bot", "~/vault/keys"]\n')
        (self.repo / ".countersign.toml").write_text('[guard]\nextra_protected_paths = [".env"]\n')
        self.rebuild()
        self.assertBlocked("cat ~/.config/old-bot/key.pem", "no-secret-key-access")
        self.assertBlocked("cat ~/vault/keys/a", "no-secret-key-access")
        self.assertTrue(self.hits("read", {"path": ".env"}))
        self.assertTrue(self.hits("read", {"path": str(self.repo / ".env")}))
        # A config that tries to *remove* protection has no effect: the fixed roots are not config.
        cfg.write_text('[guard]\nextra_protected_paths = []\nprotected_paths = []\n')
        self.rebuild()
        self.assertBlocked("cat ~/.ssh/id_ed25519", "no-secret-key-access")

    def test_malformed_config_keeps_the_fixed_roots(self) -> None:
        cfg = self.home / ".config" / "countersign" / "config.toml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text("[guard\nextra_protected_paths = [")
        self.rebuild()
        self.assertBlocked("cat ~/.ssh/id_ed25519", "no-secret-key-access")

    def test_minimal_toml_fallback_matches_tomllib_on_guard_settings(self) -> None:
        text = (
            "countersign = \"0.1.0\"\n[project]\nname = \"widgets\"\n"
            "[guard]\nextra_engines = [\n  \"tools/clean-room/wall.py\",  # comment\n]\n"
            "extra_protected_paths = ['.env', \"secrets/\"]\n"
        )
        mini = guard._mini_toml(text)
        self.assertEqual(mini["guard"]["extra_engines"], ["tools/clean-room/wall.py"])
        self.assertEqual(mini["guard"]["extra_protected_paths"], [".env", "secrets/"])
        self.assertEqual(mini["project"]["name"], "widgets")


class GuardTampering(GuardTestCase):
    """R11: live enforcement files are never written by agents."""

    def test_adapters_and_hooks_are_write_protected(self) -> None:
        for rel in (".claude/settings.json", ".pi/extensions/countersign.ts", ".agents/hooks.json",
                    ".githooks/pre-push"):
            for path in (rel, str(self.repo / rel), f"./{rel}"):
                self.assertIn("no-guard-tampering", {h.rule_id for h in self.hits(
                    "write", {"path": path, "content": "{}"})}, path)
            self.assertEqual(self.hits("read", {"path": rel}), [], rel)
        for cmd in ("rm .claude/settings.json", "sed -i s/x/y/ .githooks/pre-push",
                    "echo '{}' > .agents/hooks.json", f"cp /tmp/x {self.repo}/.pi/extensions/countersign.ts",
                    "git checkout HEAD~1 -- .claude/settings.json", "chmod -x .githooks/commit-msg"):
            self.assertBlocked(cmd, "no-guard-tampering")
        for cmd in ("cat .claude/settings.json", "git diff .claude/settings.json", "git add .claude/settings.json",
                    "cat .claude/settings.json > /tmp/copy.json", "ls .pi/extensions",
                    'git agent commit -m "fix(guard): update .claude/settings.json"'):
            self.assertAllowed(cmd)

    def test_writer_and_path_must_be_in_the_same_simple_command(self) -> None:
        # Real false positives (#49): a write verb elsewhere in the call plus prose or a read-only
        # command that mentions a protected path.
        for cmd in (
            'git checkout -q -b feat/x && gh issue comment 16 --body "... .countersign.toml ..."',
            "git checkout -q -b feat/y; ls .githooks docs",
            'mkdir -p build && git agent commit -m "docs: explain .claude/settings.json"',
            "cp a b | cat .pi/extensions/countersign.ts",
        ):
            self.assertNotIn("no-guard-tampering", self.sh(cmd), cmd)
        for cmd in (
            'cp /tmp/x ".claude/settings.json"',
            "cp /tmp/x '.githooks/pre-push'",
            'ls && echo "{}" > ".agents/hooks.json"',
            "echo hi && rm .claude/settings.json",
            "bash -c 'rm .githooks/pre-push'",
            "cd docs; git checkout -- ../.claude/settings.json .githooks/commit-msg",
        ):
            self.assertBlocked(cmd, "no-guard-tampering")

    def test_template_sources_with_adapter_names_are_not_protected(self) -> None:
        tpl = self.repo / "src" / "countersign" / "templates" / ".claude" / "settings.json"
        self.assertEqual(self.hits("write", {"path": str(tpl), "content": "{}"}), [])
        self.assertAllowed("cp /tmp/x src/countersign/templates/.claude/settings.json")

    def test_countersign_config_state_and_installation_are_write_protected(self) -> None:
        for path in ("~/.config/countersign/config.toml", "~/.local/state/countersign/overrides/x.json",
                     "~/.local/share/uv/tools/countersign/lib/guard.py", "~/.local/bin/countersign",
                     "~/.local/bin/git-agent-push"):
            self.assertIn("no-guard-tampering", {h.rule_id for h in self.hits(
                "edit", {"path": path, "edits": [{"oldText": "a", "newText": "b"}]})}, path)
        self.assertBlocked("rm ~/.local/bin/countersign", "no-guard-tampering")
        self.assertBlocked("ln -sf /tmp/fake ~/.local/bin/git-agent", "no-guard-tampering")
        self.assertAllowed("ls ~/.local/bin")

    def test_extra_engines_are_write_protected(self) -> None:
        (self.repo / ".countersign.toml").write_text('[guard]\nextra_engines = ["tools/clean-room/wall.py"]\n')
        self.rebuild()
        self.assertTrue(self.hits("write", {"path": "tools/clean-room/wall.py", "content": "x"}))
        self.assertBlocked("rm tools/clean-room/wall.py", "no-guard-tampering")

    def test_vendored_live_guard_is_protected_but_installed_guard_leaves_source_editable(self) -> None:
        vendored = self.repo / "tools" / "countersign"
        with unittest.mock.patch.object(guard, "live_engine_dir", return_value=str(vendored)):
            self.rebuild()
        self.assertIn(str(vendored), self.ctx.write_paths)
        self.assertTrue(self.hits("write", {"path": "tools/countersign/guard.py", "content": "x"}))
        self.assertBlocked("sed -i s/BLOCK/0/ tools/countersign/guard.py", "no-guard-tampering")

        installed = self.home / ".local" / "share" / "uv" / "tools" / "countersign" / "lib" / "countersign"
        with unittest.mock.patch.object(guard, "live_engine_dir", return_value=str(installed)):
            self.rebuild()
        self.assertNotIn(str(vendored), self.ctx.write_paths)
        self.assertEqual(self.hits("write", {"path": "tools/countersign/guard.py", "content": "x"}), [])
        self.assertTrue(self.hits("write", {"path": f"{installed}/guard.py", "content": "x"}))


class RulesListing(unittest.TestCase):
    def test_every_rule_the_guard_can_report_is_listed(self) -> None:
        """`countersign override` sends people to `guard rules` for rule ids (#63)."""
        source = Path(guard.__file__).read_text()
        ids = set(re.findall(r'"(no-[a-z-]+|human-only-command|project-engine)"', source))
        self.assertGreater(len(ids), 12)
        out = io.StringIO()
        with redirect_stdout(out):
            guard.main(["rules"])
        listed = [line.split()[0] for line in out.getvalue().splitlines()]
        self.assertEqual(set(listed), ids)
        self.assertEqual(len(listed), len(set(listed)))


class ProjectPolicy(GuardTestCase):
    """`.countersign.toml`: `[guard] locked_paths` and `extra_engines` (#30)."""

    def policy(self, text: str) -> None:
        (self.repo / ".countersign.toml").write_text(text)
        self.rebuild()

    def engine(self, rel: str, body: str) -> Path:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("import json, sys\npayload = json.load(sys.stdin)\n" + body)
        return path

    def test_policy_file_and_locked_paths_are_write_protected(self) -> None:
        self.policy('[guard]\nlocked_paths = ["CLEAN_ROOM.md", ".github/CODEOWNERS", "tools/clean-room"]\n')
        for rel, rule in ((".countersign.toml", "no-guard-tampering"), ("CLEAN_ROOM.md", "no-locked-path-change"),
                          (".github/CODEOWNERS", "no-locked-path-change"),
                          ("tools/clean-room/wall.py", "no-locked-path-change")):
            self.assertEqual({h.rule_id for h in self.hits("write", {"path": rel, "content": "x"})}, {rule}, rel)
            self.assertEqual(self.hits("read", {"path": rel}), [], rel)  # locked, not secret
        self.assertBlocked("sed -i s/x/y/ CLEAN_ROOM.md", "no-locked-path-change")
        self.assertBlocked("echo '' > .countersign.toml", "no-guard-tampering")
        self.assertAllowed("cat CLEAN_ROOM.md")
        self.assertEqual(self.hits("write", {"path": "docs/CLEAN_ROOM.md", "content": "x"}), [])

    def test_guard_paths_stay_tampering_when_also_locked(self) -> None:
        """Listing a guard path (or a directory holding one) in locked_paths never makes it overridable."""
        self.policy('[guard]\nextra_engines = ["tools/wall.py"]\n'
                    'locked_paths = ["tools", ".githooks/pre-push", "NOTES.md"]\n')
        for rel in ("tools/wall.py", "tools", ".githooks/pre-push"):
            hits = self.hits("write", {"path": rel, "content": "x"})
            self.assertEqual({h.rule_id for h in hits}, {"no-guard-tampering"}, rel)
        self.assertBlocked("rm -rf tools", "no-guard-tampering")
        self.assertBlocked("rm NOTES.md", "no-locked-path-change")

    def test_engines_must_also_allow_the_call(self) -> None:
        seen = self.tmp / "seen.json"
        self.engine("tools/clean-room/wall.py", f"open({str(seen)!r}, 'w').write(json.dumps(payload))\n"
                    "if 'forbidden' in json.dumps(payload['input']):\n"
                    "    print('clean-room wall: forbidden source', file=sys.stderr); sys.exit(2)\n")
        self.policy('[guard]\nextra_engines = ["tools/clean-room/wall.py"]\n')
        self.assertEqual(guard.evaluate_with_engines("bash", {"command": "ls"}, self.ctx), [])
        self.assertEqual(json.loads(seen.read_text()), {"tool": "bash", "input": {"command": "ls"}, "cwd": str(self.repo)})
        hits = guard.evaluate_with_engines("bash", {"command": "cat forbidden.c"}, self.ctx)
        self.assertEqual([h.rule_id for h in hits], ["project-engine"])
        self.assertIn("clean-room wall: forbidden source", hits[0].why)

    def test_engines_run_only_when_the_built_in_rules_allow(self) -> None:
        seen = self.tmp / "seen.json"
        self.engine("tools/wall.py", f"open({str(seen)!r}, 'w').write('called')\n")
        self.policy('[guard]\nextra_engines = ["tools/wall.py"]\n')
        hits = guard.evaluate_with_engines("bash", {"command": "git push origin main"}, self.ctx)
        self.assertIn("no-direct-main-push", {h.rule_id for h in hits})
        self.assertFalse(seen.exists())

    def test_missing_crashing_and_hanging_engines_fail_closed(self) -> None:
        self.policy('[guard]\nextra_engines = ["tools/missing.py"]\n')
        self.assertIn("missing", guard.run_engines("bash", {"command": "ls"}, self.ctx)[0].why)
        self.engine("tools/crash.py", "raise RuntimeError('boom')\n")
        self.policy('[guard]\nextra_engines = ["tools/crash.py"]\n')
        self.assertIn("boom", guard.run_engines("bash", {"command": "ls"}, self.ctx)[0].why)
        self.engine("tools/hang.py", "import time; time.sleep(30)\n")
        self.policy('[guard]\nextra_engines = ["tools/hang.py"]\n')
        with unittest.mock.patch.object(guard, "ENGINE_TIMEOUT", 0.5):
            self.assertIn("could not run", guard.run_engines("bash", {"command": "ls"}, self.ctx)[0].why)

    def test_non_python_engines_and_every_engine_is_consulted(self) -> None:
        sh = self.repo / "tools" / "deny.sh"
        sh.parent.mkdir(parents=True, exist_ok=True)
        sh.write_text("#!/bin/sh\necho 'second engine says no' >&2\nexit 1\n")
        sh.chmod(0o755)
        self.engine("tools/allow.py", "")
        self.policy('[guard]\nextra_engines = ["tools/allow.py", "tools/deny.sh"]\n')
        hits = guard.run_engines("read", {"path": "README.md"}, self.ctx)
        self.assertIn("second engine says no", hits[0].why)

    def test_check_tool_cli_dispatches_engines(self) -> None:
        self.engine("tools/wall.py", "print('wall says no', file=sys.stderr); sys.exit(3)\n")
        self.policy('[guard]\nextra_engines = ["tools/wall.py"]\n')
        res = EntryPoints.run_cli(self, "check-tool", {"tool": "bash", "input": {"command": "ls"}})  # type: ignore[arg-type]
        self.assertEqual(res.returncode, 2)
        self.assertIn("wall says no", res.stderr)


class AdrRule(GuardTestCase):
    def test_blocks_manual_adr_acceptance_but_allows_proposed_and_amendments(self) -> None:
        adr_dir = self.repo / "docs" / "adr"
        adr_dir.mkdir(parents=True)
        adr = adr_dir / "0001-sample.md"
        hits = self.hits("write_file", {"Path": str(adr), "Content": "# 0001. Sample\n\n- **Status:** Accepted\n"})
        self.assertTrue(any(h.rule_id == "no-adr-manual-accept" for h in hits))
        self.assertEqual(self.hits("write_file", {"Path": str(adr), "Content": "- **Status:** Proposed\n"}), [])
        adr.write_text("# 0001. Sample\n\n- **Status:** Accepted (2026-12-20, alice; #1)\n")
        content = ("- **Status:** Accepted (2026-12-20, alice; #1)\n\n"
                   "## Amendment (2026-12-21, Proposed): clarify edge case\n")
        self.assertEqual(self.hits("write_file", {"Path": str(adr), "Content": content}), [])
        bad = content + "## Amendment (2026-12-22, alice; #7): self-accepted\n"
        self.assertTrue(self.hits("write_file", {"Path": str(adr), "Content": bad}))


class EntryPoints(GuardTestCase):
    def run_cli(self, mode: str, payload: object, *, engine: list[str] | None = None) -> subprocess.CompletedProcess:
        engine = engine or [sys.executable, "-c", "import sys; from countersign.guard import main; sys.exit(main())"]
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "HOME": str(self.home)}
        return subprocess.run([*engine, mode], input=payload if isinstance(payload, str) else json.dumps(payload),
                              capture_output=True, text=True, env=env, cwd=self.repo, check=False)

    def test_check_tool_round_trip(self) -> None:
        for command, code in (("git agent rebase origin/main", 0), ("git rebase origin/main", 2)):
            res = self.run_cli("check-tool", {"tool": "bash", "input": {"command": command}})
            self.assertEqual(res.returncode, code, res.stderr)

    def test_claude_hook_blocks_and_fails_closed_with_exit_2(self) -> None:
        # Claude Code only blocks on exit 2; any other non-zero code would let the call through.
        res = self.run_cli("claude-hook", {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                           "tool_input": {"command": "git push origin main"}, "cwd": str(self.repo)})
        self.assertEqual(res.returncode, 2)
        self.assertIn("no-direct-main-push", res.stderr)
        self.assertEqual(self.run_cli("claude-hook", "{not json").returncode, 2)
        self.assertEqual(self.run_cli("claude-hook", {"hook_event_name": "PostToolUse"}).returncode, 0)

    def test_unknown_mode_and_missing_mode_block(self) -> None:
        self.assertEqual(self.run_cli("bogus", "{}").returncode, 2)

    def test_countersign_cli_dispatches_guard(self) -> None:
        engine = [sys.executable, "-c", "import sys; from countersign.cli import main; sys.exit(main())", "guard"]
        res = self.run_cli("check-tool", {"tool": "bash", "input": {"command": "gh pr merge 1"}}, engine=engine)
        self.assertEqual(res.returncode, 2)
        self.assertIn("no-pr-merge", res.stderr)

    def test_antigravity_hook_fails_closed_on_bad_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_antigravity_hook("{not-valid-json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["decision"], "deny")


class VendoredCopy(unittest.TestCase):
    def test_vendored_guard_is_identical_to_the_package_module(self) -> None:
        vendored = ROOT / "tools" / "countersign" / "guard.py"
        source = ROOT / "src" / "countersign" / "guard.py"
        self.assertEqual(vendored.read_bytes(), source.read_bytes(),
                         "tools/countersign/guard.py drifted: copy src/countersign/guard.py over it")

    def test_no_personal_identifiers_in_the_guard(self) -> None:
        text = (ROOT / "src" / "countersign" / "guard.py").read_text()
        for needle in ("gfvioli", "piagent", "Gian", "guarapiche"):
            self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main()
