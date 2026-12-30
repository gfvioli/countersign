"""Signed guard overrides (design 0005): the payload rules, the guard honouring only valid overrides
(real ssh-keygen signatures), compatibility with ledge-rs's lock.py files, and the CLI ceremony on a
pseudo-terminal."""

from __future__ import annotations

import datetime as dt
import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from countersign import config, guard, override, presence
from countersign.override import OverrideError

ROOT = Path(__file__).resolve().parents[1]
PRINCIPAL = "alice@example.com"
CANCEL = "countersign exec -- gh run cancel 42"


def keygen(path: Path, passphrase: str = "") -> Path:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-C", "t", "-f", str(path)],
                   check=True, capture_output=True)
    return path


def sign(payload: bytes, key: Path) -> bytes:
    return subprocess.run(["ssh-keygen", "-Y", "sign", "-n", override.NAMESPACE, "-f", str(key)], input=payload,
                          capture_output=True, check=True).stdout


class PayloadTests(unittest.TestCase):
    def test_never_overridable_rules_and_validation(self) -> None:
        for rule in override.NEVER:
            with self.assertRaises(OverrideError):
                override.make_payload(rule, "acme/widgets", 60, "x", PRINCIPAL)
        for rule, repo, reason in (("Bad Rule", "acme/widgets", "x"), ("no-ci-cancel", "acme", "x"),
                                   ("no-ci-cancel", "acme/widgets", "  ")):
            with self.assertRaises(OverrideError):
                override.make_payload(rule, repo, 60, reason, PRINCIPAL)
        p = override.make_payload("no-ci-cancel", "*", 1800, " flaky runner ", PRINCIPAL,
                                  now=dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
        self.assertEqual((p["not_before"], p["not_after"], p["reason"]), ("2026-01-01T00:00:00Z", "2026-01-01T00:30:00Z",
                                                                          "flaky runner"))
        self.assertEqual(set(p), {"created_by", "nonce", "not_after", "not_before", "reason", "repo", "rule"})

    def test_durations(self) -> None:
        self.assertEqual(override.parse_duration("30m"), 1800)
        self.assertEqual(override.parse_duration("8h"), 8 * 3600)
        for bad in ("9h", "0m", "30", "1d", "forever"):
            with self.assertRaises(OverrideError):
                override.parse_duration(bad)


@unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen not installed")
class GuardHonoursOverrides(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.repo = self.home / "code" / "widgets"
        self.repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        subprocess.run(["git", "remote", "add", "origin", "git@github.com:acme/widgets.git"], cwd=self.repo, check=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        patcher = mock.patch.dict(os.environ, {**env, "HOME": str(self.home)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.paths = config.default_paths()
        self.key = keygen(self.tmp / "human")
        anchor = presence.trust_anchor(self.paths)
        anchor.parent.mkdir(parents=True)
        anchor.write_text(f"{PRINCIPAL} {(self.tmp / 'human.pub').read_text()}")
        self.ctx = guard.build_context(cwd=str(self.repo), home=str(self.home))

    def blocked(self, cmd: str = CANCEL) -> set[str]:
        return {h.rule_id for h in guard.evaluate_with_engines("bash", {"command": cmd}, self.ctx)}

    def grant(self, rule: str = "no-ci-cancel", repo: str = "acme/widgets", key: Path | None = None,
              seconds: int = 1800, start: dt.datetime | None = None, tamper: bool = False) -> str:
        payload = override.make_payload("no-ci-cancel", repo, seconds, "flaky runner", PRINCIPAL, now=start)
        payload["rule"] = rule  # also used to forge never-overridable rules
        data = override.canonical(payload)
        signature = sign(data, key or self.key)
        if tamper:
            data = data.replace(b"flaky runner", b"anything goes")
        return override.write_override(self.paths, data, signature)

    def test_a_valid_override_relaxes_exactly_its_rule(self) -> None:
        self.assertEqual(self.blocked(), {"no-ci-cancel"})
        oid = self.grant()
        self.assertEqual(self.blocked(), set())
        self.assertIn("no-pr-merge", self.blocked("countersign exec -- gh pr merge 3"))
        log = [json.loads(line) for line in (self.paths.state_dir / "audit.log").read_text().splitlines()]
        self.assertEqual((log[-1]["event"], log[-1]["rule"], log[-1]["id"]), ("override.used", "no-ci-cancel", oid))

    def test_locked_paths_are_overridable_but_the_guard_is_not(self) -> None:
        (self.repo / ".countersign.toml").write_text(
            '[guard]\nextra_engines = ["tools/wall.py"]\nlocked_paths = ["CLEAN_ROOM.md"]\n')
        self.ctx = guard.build_context(cwd=str(self.repo), home=str(self.home))

        def rules(path: str) -> set[str]:
            hits = guard.evaluate_tool_call("write", {"path": path, "content": "x"}, self.ctx)
            return {h.rule_id for h in guard.apply_overrides(hits, self.ctx)}

        self.assertEqual(rules("CLEAN_ROOM.md"), {"no-locked-path-change"})
        self.grant(rule="no-locked-path-change")
        self.assertEqual(rules("CLEAN_ROOM.md"), set())
        for path in ("tools/wall.py", ".countersign.toml", ".githooks/pre-push"):
            self.assertEqual(rules(path), {"no-guard-tampering"}, path)
        self.assertIn("no-guard-tampering", self.blocked("cp CLEAN_ROOM.md tools/wall.py"))

    def test_all_repos(self) -> None:
        self.grant(repo="*")
        self.assertEqual(self.blocked(), set())

    def test_invalid_overrides_are_ignored(self) -> None:
        now = dt.datetime.now(dt.UTC)
        stranger = keygen(self.tmp / "stranger")
        cases = {
            "other repository": dict(repo="acme/gadgets"),
            "expired": dict(start=now - dt.timedelta(hours=2), seconds=3600),
            "not yet valid": dict(start=now + dt.timedelta(hours=1)),
            "longer than 8 h": dict(start=now - dt.timedelta(minutes=1), seconds=9 * 3600),
            "signed by a key outside the anchor": dict(key=stranger),
            "tampered payload": dict(tamper=True),
            "another rule": dict(rule="no-package-publish"),
        }
        for why, kw in cases.items():
            shutil.rmtree(override.overrides_dir(self.paths), ignore_errors=True)
            self.grant(**kw)
            self.assertEqual(self.blocked(), {"no-ci-cancel"}, why)

    def test_never_overridable_rules_stay_blocked_even_when_signed(self) -> None:
        self.grant(rule="no-secret-key-access")
        self.grant(rule="no-guard-tampering")
        self.assertIn("no-secret-key-access", self.blocked("cat ~/.ssh/id_ed25519"))
        self.assertIn("no-guard-tampering", self.blocked("rm .githooks/pre-push"))

    def test_ledge_rs_lock_files_are_the_same_format(self) -> None:
        # Exactly what ledge-rs's tools/clean-room/lock.py writes.
        payload = override.make_payload("no-ci-cancel", "acme/widgets", 600, "via ledge-rs", PRINCIPAL)
        data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        folder = override.overrides_dir(self.paths)
        folder.mkdir(parents=True)
        (folder / "0123456789abcdef.json").write_text(
            json.dumps({"payload_bytes": data.decode("utf-8"), "signature": sign(data, self.key).decode()}))
        self.assertEqual(self.blocked(), set())
        listed = override.load_all(self.paths)
        self.assertEqual((listed[0].id, listed[0].status), ("0123456789abcdef", "active"))

    def test_revoke(self) -> None:
        oid = self.grant()
        self.assertTrue(override.revoke(self.paths, oid))
        self.assertFalse(override.revoke(self.paths, oid))
        self.assertEqual(self.blocked(), {"no-ci-cancel"})
        with self.assertRaises(OverrideError):
            override.revoke(self.paths, "../../etc/passwd")


@unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen not installed")
class CliCeremony(unittest.TestCase):
    """`countersign override` with a passphrase typed on a pseudo-terminal: one prompt."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.paths = config.default_paths({"HOME": str(self.home)})
        key = keygen(self.tmp / "human", "pw for test")
        anchor = presence.trust_anchor(self.paths)
        anchor.parent.mkdir(parents=True)
        anchor.write_text(f"{PRINCIPAL} {(self.tmp / 'human.pub').read_text()}")
        self.paths.config_file.write_text(
            f'version = 1\n[human]\ngithub_login = "alice"\nname = "A"\nemail = "{PRINCIPAL}"\n'
            f'signing_key = "{key}.pub"\n')

    def run_pty(self, passphrase: str, *argv: str) -> tuple[int, str, int]:
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "src")}
        code = f"import sys; from countersign.cli import main; sys.exit(main({['override', *argv]!r}))"
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, "-c", code], env)
        out, prompts, deadline = b"", 0, time.time() + 30
        try:
            while time.time() < deadline:
                if not select.select([fd], [], [], 0.2)[0]:
                    continue
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
                if out.rstrip().endswith(b":") and b"Enter passphrase" in out.splitlines()[-1]:
                    os.write(fd, passphrase.encode() + b"\n")
                    out += b"\n"
                    prompts += 1
        finally:
            _, status = os.waitpid(pid, 0)
            os.close(fd)
        return os.waitstatus_to_exitcode(status), out.decode("utf-8", "replace"), prompts

    def test_create_list_revoke(self) -> None:
        code, out, prompts = self.run_pty("pw for test", "no-ci-cancel", "--for", "15m", "--reason", "flaky runner",
                                          "--repo", "acme/widgets")
        self.assertEqual(code, 0, out)
        self.assertEqual(prompts, 1, "one passphrase prompt (design 0005)")
        items = override.load_all(self.paths)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0].payload["rule"], items[0].payload["repo"], items[0].status),
                         ("no-ci-cancel", "acme/widgets", "active"))
        self.assertEqual(items[0].payload["created_by"], PRINCIPAL)
        events = [json.loads(line)["event"] for line in (self.paths.state_dir / "audit.log").read_text().splitlines()]
        self.assertIn("override.created", events)

    def test_wrong_passphrase_and_never_rules_create_nothing(self) -> None:
        code, out, _ = self.run_pty("wrong", "no-ci-cancel", "--reason", "x", "--repo", "acme/widgets")
        self.assertEqual(code, 3, out)
        code, out, prompts = self.run_pty("pw for test", "no-secret-key-access", "--reason", "x", "--repo", "acme/w")
        self.assertEqual((code, prompts), (3, 0), out)
        self.assertEqual(override.load_all(self.paths), [])


if __name__ == "__main__":
    unittest.main()
