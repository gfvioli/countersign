"""`countersign identity add human` end to end (design 0002, 0005 bootstrap): throwaway keys in a
scratch HOME, a fake `gh` first on PATH, and a pseudo-terminal that plays the human typing
passphrases."""

from __future__ import annotations

import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOREPLY = "1000002+alice@users.noreply.github.com"
OLD, NEW = "old passphrase one", "new passphrase two"

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
st = os.environ["FAKE_GH_STATE"]
state = json.load(open(st)) if os.path.exists(st) else {"keys": [], "titles": []}
a = sys.argv[1:]
if a[:2] == ["api", "user"]:
    print(json.dumps({"login": "alice", "id": 1000002, "name": "Alice Example"}))
elif a[:1] == ["api"] and a[1] == "users/alice/ssh_signing_keys":
    print(json.dumps([{"key": k} for k in state["keys"]]))
elif a[:2] == ["ssh-key", "add"]:
    if os.environ.get("FAKE_GH_DENY"):
        print("HTTP 404: needs the admin:ssh_signing_key scope", file=sys.stderr)
        sys.exit(1)
    state["keys"].append(" ".join(open(a[2]).read().split()[:2]))
    state["titles"].append(a[a.index("--title") + 1])
    json.dump(state, open(st, "w"))
else:
    print("unexpected gh call: " + " ".join(a), file=sys.stderr)
    sys.exit(2)
'''
PROMPT = re.compile(rb"passphrase[^\n]*: ?$", re.IGNORECASE)


@unittest.skipUnless(shutil.which("ssh-keygen") and shutil.which("git"), "needs ssh-keygen and git")
class AddHumanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        (self.home / ".ssh").mkdir(parents=True)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        self.state = self.tmp / "gh-state.json"
        self.env = {
            "HOME": str(self.home), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(ROOT / "src"), "GIT_CONFIG_NOSYSTEM": "1", "FAKE_GH_STATE": str(self.state),
            "SSH_AUTH_SOCK": "/nonexistent/agent.sock",
        }
        self.key = self.home / ".ssh" / "id_ed25519_signing"
        self.anchor = self.home / ".config" / "countersign" / "credentials" / "human" / "allowed_signers"
        self.config = self.home / ".config" / "countersign" / "config.toml"

    def keygen(self, path: Path, passphrase: str) -> Path:
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-C", "t", "-f", str(path)],
                       check=True, capture_output=True)
        return path

    def material(self, key: Path) -> str:
        return " ".join(Path(str(key) + ".pub").read_text().split()[:2])

    def run_on_pty(self, answers: list[str], *argv: str, env: dict | None = None,
                   timeout: float = 60) -> tuple[int, str, int]:
        """Run `countersign identity add human ...` with a pty as controlling terminal; answer each
        passphrase prompt with the next entry of `answers`. Returns (exit, output, prompts seen)."""
        code = ("import sys; from countersign.cli import main; "
                f"sys.exit(main(['identity', 'add', 'human', *{list(argv)!r}]))")
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, "-c", code], {**self.env, **(env or {})})
        out, prompts, deadline = b"", 0, time.time() + timeout
        try:
            while time.time() < deadline:
                ready, _, _ = select.select([fd], [], [], 0.2)
                if not ready:
                    continue
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
                if PROMPT.search(out):
                    answer = answers[prompts] if prompts < len(answers) else ""
                    os.write(fd, answer.encode() + b"\n")
                    out += b"\n"
                    prompts += 1
        finally:
            _, status = os.waitpid(pid, 0)
            os.close(fd)
        return os.waitstatus_to_exitcode(status), out.decode("utf-8", "replace"), prompts

    def gh_state(self) -> dict:
        return json.loads(self.state.read_text()) if self.state.exists() else {"keys": [], "titles": []}

    def git_global(self, *args: str) -> str:
        return subprocess.run(["git", "config", "--global", *args], env=self.env, capture_output=True,
                              text=True, check=False).stdout.strip()

    # --- first run ---------------------------------------------------------------------------

    def test_first_run_bootstraps_anchor_config_github_and_git(self) -> None:
        self.keygen(self.key, OLD)
        code, out, prompts = self.run_on_pty([OLD])
        self.assertEqual(code, 0, out)
        self.assertEqual(prompts, 1)  # the live test signature
        self.assertIn("trust anchor created", out)
        self.assertEqual(self.anchor.read_text(), f"{NOREPLY} {self.material(self.key)}\n")
        self.assertEqual(self.anchor.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.anchor.parent.stat().st_mode & 0o777, 0o700)
        cfg = self.config.read_text()
        self.assertIn('github_login = "alice"', cfg)
        self.assertIn(f'email = "{NOREPLY}"', cfg)
        self.assertIn(f'signing_key = "{self.key}.pub"', cfg)
        self.assertEqual(self.gh_state()["keys"], [self.material(self.key)])
        self.assertTrue(self.gh_state()["titles"][0].startswith("countersign-"))
        include = self.git_global("--get-all", "include.path")
        self.assertTrue(include.endswith("human.gitconfig"), include)
        self.assertEqual(self.git_global("--includes", "commit.gpgsign"), "true")
        self.assertEqual(self.git_global("--includes", "user.signingkey"), f"{self.key}.pub")
        # Idempotent include: a second refresh run doesn't add another line.
        code, out, _ = self.run_on_pty([OLD])
        self.assertEqual(code, 0, out)
        self.assertIn("trust anchor unchanged", out)
        self.assertIn("already a GitHub signing key", out)
        self.assertEqual(len(self.git_global("--get-all", "include.path").splitlines()), 1)

    def test_creates_a_key_when_none_exists(self) -> None:
        code, out, prompts = self.run_on_pty([NEW, NEW, NEW])
        self.assertEqual(code, 0, out)
        self.assertEqual(prompts, 3)  # new passphrase, confirmation, test signature
        self.assertTrue(self.key.is_file())
        res = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(self.key)], capture_output=True, check=False)
        self.assertNotEqual(res.returncode, 0, "the generated key must be passphrase-protected")

    def test_refusals_write_nothing(self) -> None:
        self.keygen(self.key, "")
        code, out, _ = self.run_on_pty([])
        self.assertEqual(code, 3, out)
        self.assertIn("without a passphrase", out)

        self.key.unlink()
        Path(str(self.key) + ".pub").unlink()
        self.keygen(self.key, OLD)
        code, out, _ = self.run_on_pty(["wrong"])
        self.assertEqual(code, 3, out)

        code, out, _ = self.run_on_pty([OLD], env={"FAKE_GH_DENY": "1"})
        self.assertEqual(code, 1, out)
        self.assertIn("admin:ssh_signing_key", out)

        self.assertFalse(self.anchor.exists())
        self.assertFalse(self.config.exists())

    def test_no_terminal_is_refused(self) -> None:
        self.keygen(self.key, OLD)
        res = subprocess.run(
            [sys.executable, "-c", "import sys; from countersign.cli import main; "
             "sys.exit(main(['identity', 'add', 'human']))"],
            env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL, start_new_session=True,
            check=False,
        )
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertIn("interactive terminal", res.stderr)

    # --- after the anchor exists ---------------------------------------------------------------

    def test_a_different_key_needs_rotate_and_a_proof_with_the_old_key(self) -> None:
        self.keygen(self.key, OLD)
        self.assertEqual(self.run_on_pty([OLD])[0], 0)
        new_key = self.keygen(self.home / ".ssh" / "id_new", NEW)

        code, out, _ = self.run_on_pty([NEW], "--key", str(new_key))
        self.assertEqual(code, 3, out)
        self.assertIn("--rotate", out)

        # An agent that does not know the old passphrase cannot rotate the anchor to its key.
        code, out, _ = self.run_on_pty(["guess", NEW], "--key", str(new_key), "--rotate")
        self.assertEqual(code, 3, out)
        self.assertIn(self.material(self.key), self.anchor.read_text())

        code, out, prompts = self.run_on_pty([OLD, NEW], "--key", str(new_key), "--rotate")
        self.assertEqual(code, 0, out)
        self.assertEqual(prompts, 2)  # presence with the old key, test signature with the new one
        self.assertIn("trust anchor rotated", out)
        self.assertEqual(self.anchor.read_text(), f"{NOREPLY} {self.material(new_key)}\n")
        self.assertIn(f'signing_key = "{new_key}.pub"', self.config.read_text())
        self.assertIn(self.material(new_key), self.gh_state()["keys"])

    def test_existing_agents_survive_the_config_rewrite(self) -> None:
        self.config.parent.mkdir(parents=True)
        self.config.write_text(
            'version = 1\n[[agent]]\nname = "personal"\napp_owner = "alice"\napp_id = 7\n'
            'app_slug = "alice-agent"\nbot_user_id = 8\nscopes = ["alice/*", "alice/widgets"]\n'
        )
        self.keygen(self.key, OLD)
        self.assertEqual(self.run_on_pty([OLD])[0], 0)
        cfg = self.config.read_text()
        self.assertIn('scopes = ["alice/*", "alice/widgets"]', cfg)
        self.assertIn("[human]", cfg)

    def test_an_anchor_written_by_another_tool_without_a_config(self) -> None:
        # e.g. ledge-rs's clean-room unlock wrote the design 0005 anchor before countersign ran.
        self.keygen(self.key, OLD)
        self.anchor.parent.mkdir(parents=True)
        original = f"alice@example.com {self.material(self.key)} other-tool-comment\n"
        self.anchor.write_text(original)
        self.anchor.chmod(0o600)
        self.gh_state_write([self.material(self.key)])

        code, out, prompts = self.run_on_pty([OLD])
        self.assertEqual(code, 0, out)
        self.assertEqual(prompts, 1)  # the presence proof against the existing anchor
        self.assertIn("trust anchor unchanged", out)
        self.assertEqual(self.anchor.read_text(), original, "an existing anchor is never rewritten")
        self.assertIn(f'signing_key = "{self.key}.pub"', self.config.read_text())

        # A key the anchor doesn't hold proves nothing.
        self.config.unlink()
        other = self.keygen(self.home / ".ssh" / "id_other", NEW)
        code, out, _ = self.run_on_pty([NEW], "--key", str(other))
        self.assertEqual(code, 3, out)
        self.assertFalse(self.config.exists())

    def test_an_anchor_with_allowed_signers_options(self) -> None:
        # ledge-rs writes: <email> namespaces="countersign-presence,countersign-override" <key>
        self.keygen(self.key, OLD)
        self.anchor.parent.mkdir(parents=True)
        original = (f'alice@example.com namespaces="countersign-presence,countersign-override" '
                    f"{self.material(self.key)} t\n")
        self.anchor.write_text(original)
        self.anchor.chmod(0o600)
        self.gh_state_write([self.material(self.key)])
        code, out, prompts = self.run_on_pty([OLD])
        self.assertEqual(code, 0, out)
        self.assertEqual(prompts, 1)
        self.assertEqual(self.anchor.read_text(), original)

    def gh_state_write(self, keys: list[str]) -> None:
        self.state.write_text(json.dumps({"keys": keys, "titles": []}))

    def test_a_broken_config_is_never_overwritten(self) -> None:
        self.config.parent.mkdir(parents=True)
        self.config.write_text("version = [")
        self.keygen(self.key, OLD)
        code, out, _ = self.run_on_pty([OLD])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.config.read_text(), "version = [")


if __name__ == "__main__":
    unittest.main()
