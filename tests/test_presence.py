"""Presence proofs (design 0005): throwaway SSH keys, a scratch trust anchor, and a pseudo-terminal
harness that plays the human typing the passphrase."""

from __future__ import annotations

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

from countersign import config, presence
from countersign.presence import PresenceError, PresenceSetupError

ROOT = Path(__file__).resolve().parents[1]
PASSPHRASE = "correct horse battery staple"
PRINCIPAL = "alice@example.com"


def keygen(path: Path, passphrase: str) -> Path:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-C", "test", "-f", str(path)],
                   check=True, capture_output=True)
    return path


@unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen not installed")
class PresenceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.paths = config.default_paths({"HOME": str(self.home)})
        keys = self.home / "keys"
        keys.mkdir()
        self.key = keygen(keys / "human", PASSPHRASE)
        self.open_key = keygen(keys / "unprotected", "")
        self.stranger = keygen(keys / "stranger", "")
        self.anchor = presence.trust_anchor(self.paths)
        self.anchor.parent.mkdir(parents=True)
        self.write_anchor(self.key)

    def write_anchor(self, key: Path) -> None:
        self.anchor.write_text(f"{PRINCIPAL} {Path(str(key) + '.pub').read_text()}")


class SignVerifyTests(PresenceTestCase):
    """Signature checks, using an unprotected key so no terminal is needed."""

    def setUp(self) -> None:
        super().setUp()
        self.write_anchor(self.open_key)
        self.payload = presence.make_challenge("presence check", ["a"], "acme/widgets")

    def test_valid_signature_is_accepted(self) -> None:
        sig = presence.sign(self.payload, self.open_key)
        presence.verify(self.payload, sig, self.anchor, PRINCIPAL)

    def test_wrong_namespace_tampered_payload_other_key_or_principal_are_rejected(self) -> None:
        other_ns = presence.sign(self.payload, self.open_key, "countersign-override")
        with self.assertRaises(PresenceError):
            presence.verify(self.payload, other_ns, self.anchor, PRINCIPAL)
        sig = presence.sign(self.payload, self.open_key)
        with self.assertRaises(PresenceError):
            presence.verify(self.payload.replace(b"acme", b"evil"), sig, self.anchor, PRINCIPAL)
        with self.assertRaises(PresenceError):
            presence.verify(self.payload, sig, self.anchor, "mallory@example.com")
        with self.assertRaises(PresenceError):
            presence.verify(self.payload, presence.sign(self.payload, self.stranger), self.anchor, PRINCIPAL)

    def test_freshness_window(self) -> None:
        now = time.time()
        presence.check_fresh(presence.make_challenge("x", None, None, now=now - 100), now=now)
        for issued in (now - 121, now + 60):
            with self.assertRaises(PresenceError):
                presence.check_fresh(presence.make_challenge("x", None, None, now=issued), now=now)

    def test_challenge_is_canonical_and_binds_the_arguments(self) -> None:
        a = json.loads(presence.make_challenge("protect", {"x": 1}, "acme/widgets", now=1))
        b = json.loads(presence.make_challenge("protect", {"x": 2}, "acme/widgets", now=1))
        self.assertNotEqual(a["args_sha256"], b["args_sha256"])
        self.assertNotEqual(a["nonce"], b["nonce"])
        self.assertEqual(set(a), {"action", "args_sha256", "repo", "host", "nonce", "issued_at"})
        self.assertEqual(presence.canonical(a), presence.canonical(dict(reversed(list(a.items())))))


class SetupChecks(PresenceTestCase):
    def test_empty_passphrase_keys_are_refused(self) -> None:
        with self.assertRaises(PresenceError) as ctx:
            presence.refuse_empty_passphrase(self.open_key)
        self.assertIn("without a passphrase", str(ctx.exception))
        presence.refuse_empty_passphrase(self.key)

    def test_missing_terminal_anchor_and_key(self) -> None:
        with self.assertRaises(PresenceError):
            presence.open_terminal(str(self.home / "no-tty"))
        self.anchor.unlink()
        with self.assertRaises(PresenceSetupError) as ctx:
            presence.anchor_principal(self.anchor)
        self.assertIn("identity add human", str(ctx.exception))
        self.anchor.write_text("# only comments\n")
        with self.assertRaises(PresenceSetupError):
            presence.anchor_principal(self.anchor)
        with self.assertRaises(PresenceSetupError):
            presence.refuse_empty_passphrase(self.home / "missing")

    def test_agent_and_askpass_are_removed_from_the_signing_environment(self) -> None:
        os.environ["SSH_AUTH_SOCK"] = "/tmp/agent.sock"
        os.environ["SSH_ASKPASS"] = "/bin/echo"
        try:
            env = presence._isolated_env()
        finally:
            del os.environ["SSH_AUTH_SOCK"], os.environ["SSH_ASKPASS"]
        self.assertNotIn("SSH_AUTH_SOCK", env)
        self.assertNotIn("SSH_ASKPASS", env)
        self.assertEqual(env["SSH_ASKPASS_REQUIRE"], "never")

    def test_private_key_path_from_the_configured_public_key(self) -> None:
        self.assertEqual(presence.private_key_path("/k/id_ed25519_signing.pub"), Path("/k/id_ed25519_signing"))
        self.assertEqual(presence.private_key_path("/k/id"), Path("/k/id"))


class Ceremony(PresenceTestCase):
    """The full proof, with a pseudo-terminal as the child's controlling terminal."""

    def write_config(self, signing_key: Path) -> None:
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.config_file.write_text(
            'version = 1\n[human]\ngithub_login = "alice"\nname = "Alice"\n'
            f'email = "{PRINCIPAL}"\nsigning_key = "{signing_key}.pub"\n'
        )

    def run_cli_on_pty(self, passphrase: str | None, *, timeout: float = 30) -> tuple[int, str]:
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "src"),
               "SSH_AUTH_SOCK": "/nonexistent/agent.sock"}
        code = "import sys; from countersign.cli import main; sys.exit(main(['presence', 'check']))"
        pid, fd = pty.fork()
        if pid == 0:  # child: the pty is now its controlling terminal
            os.execve(sys.executable, [sys.executable, "-c", code], env)
        out = b""
        sent = False
        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                ready, _, _ = select.select([fd], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out += chunk
                if not sent and b"Enter passphrase" in out:
                    os.write(fd, (passphrase or "").encode() + b"\n")
                    sent = True
        finally:
            _, status = os.waitpid(pid, 0)
            os.close(fd)
        return os.waitstatus_to_exitcode(status), out.decode("utf-8", "replace")

    def test_the_human_typing_the_passphrase_proves_presence(self) -> None:
        self.write_config(self.key)
        code, out = self.run_cli_on_pty(PASSPHRASE)
        self.assertEqual(code, 0, out)
        self.assertIn("action:  presence check", out)  # shown before the passphrase prompt
        self.assertIn(f"presence proved: {PRINCIPAL}", out)
        log = presence.audit_log(self.paths)
        entry = json.loads(log.read_text().splitlines()[-1])
        self.assertEqual((entry["event"], entry["action"]), ("presence", "presence check"))
        self.assertEqual(oct(log.stat().st_mode & 0o777), "0o600")

    def test_wrong_passphrase_is_refused(self) -> None:
        self.write_config(self.key)
        code, out = self.run_cli_on_pty("not the passphrase")
        self.assertEqual(code, 3, out)
        self.assertFalse(presence.audit_log(self.paths).exists())

    def test_a_key_the_trust_anchor_does_not_list_is_refused(self) -> None:
        # e.g. an agent in an unsupported harness pointed config.toml at its own key
        stranger = keygen(self.home / "keys" / "agent-made", "agentpass")
        self.write_config(stranger)
        code, out = self.run_cli_on_pty("agentpass")
        self.assertEqual(code, 3, out)
        self.assertIn("does not verify against the trust anchor", out)

    def test_no_controlling_terminal_is_refused_before_anything_else(self) -> None:
        self.write_config(self.key)
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "src")}
        res = subprocess.run(
            [sys.executable, "-c", "import sys; from countersign.cli import main; sys.exit(main(['presence', 'check']))"],
            env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, start_new_session=True, check=False,
        )
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertIn("interactive terminal", res.stderr)

    def test_missing_human_identity(self) -> None:
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.config_file.write_text("version = 1\n")
        code, out = self.run_cli_on_pty(None, timeout=10)
        self.assertEqual(code, 1, out)
        self.assertIn("identity add human", out)


if __name__ == "__main__":
    unittest.main()
