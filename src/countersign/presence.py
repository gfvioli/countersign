"""Proof of presence for human-only actions (ADR 0005, design 0005).

An agent shares the human's shell environment, so it can answer any prompt. The proof therefore
asks for the one thing an agent can never produce: a fresh signature from the human's
passphrase-protected SSH signing key, typed at the controlling terminal.

1. Open the controlling terminal (`/dev/tty`); without one, refuse.
2. Refuse keys that open with an empty passphrase.
3. Show the action on the terminal, so a passphrase is never typed "blind".
4. Build a canonical JSON challenge {action, args_sha256, repo, host, nonce, issued_at}.
5. Sign it with `ssh-keygen -Y sign`, with ssh-agent and askpass removed from the environment,
   so ssh-keygen must ask for the passphrase on the terminal.
6. Verify the exact signed bytes with `ssh-keygen -Y verify` against the trust anchor
   (`credentials/human/allowed_signers`, which agents can't touch), and require freshness.
7. Append the proof to the audit log.

The signing principal and public key come only from the trust anchor, never from `config.toml`;
the config only names which private key file to sign with. A config pointing at another key
produces a signature that does not verify.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from countersign.config import Paths

NAMESPACE = "countersign-presence"
MAX_AGE = 120  # seconds between issuing the challenge and accepting the signature
TTY = "/dev/tty"
_SCRUBBED_ENV = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "SSH_ASKPASS", "DISPLAY", "WAYLAND_DISPLAY")


class PresenceError(Exception):
    """The human's presence was not proved; the action must not run (exit code 3)."""


class PresenceSetupError(Exception):
    """Something needed for the proof is missing or broken (exit code 1)."""


def trust_anchor(paths: Paths) -> Path:
    return paths.credentials_dir / "human" / "allowed_signers"


def audit_log(paths: Paths) -> Path:
    return paths.state_dir / "audit.log"


def _ssh_keygen() -> str:
    exe = shutil.which("ssh-keygen")
    if not exe:
        raise PresenceSetupError("ssh-keygen is required for presence proofs but was not found on PATH")
    return exe


def _isolated_env() -> dict[str, str]:
    """No ssh-agent and no askpass: the passphrase can only come from the terminal."""
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV}
    env["SSH_ASKPASS_REQUIRE"] = "never"
    return env


def anchor_principal(anchor: Path) -> str:
    """The first principal listed in the trust anchor (`allowed_signers` format)."""
    try:
        lines = anchor.read_text().splitlines()
    except FileNotFoundError:
        raise PresenceSetupError(
            f"no trust anchor at {anchor}; a human creates it with `countersign identity add human`"
        ) from None
    except OSError as exc:
        raise PresenceSetupError(f"cannot read the trust anchor {anchor}: {exc.strerror}") from None
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#"):
            return line.split()[0].split(",")[0]
    raise PresenceSetupError(f"the trust anchor {anchor} lists no signer")


def private_key_path(signing_key: str) -> Path:
    """`[human] signing_key` names the public key; the private key sits next to it."""
    pub = Path(os.path.expanduser(signing_key))
    return pub.with_suffix("") if pub.suffix == ".pub" else pub


def refuse_empty_passphrase(private_key: Path) -> None:
    if not private_key.is_file():
        raise PresenceSetupError(f"signing key {private_key} not found")
    res = subprocess.run(
        [_ssh_keygen(), "-y", "-P", "", "-f", str(private_key)],
        capture_output=True, env=_isolated_env(), stdin=subprocess.DEVNULL, check=False,
    )
    if res.returncode == 0:
        raise PresenceError(
            f"{private_key} opens without a passphrase, so an agent could sign with it. "
            f"Set one first: ssh-keygen -p -f {private_key}"
        )


def open_terminal(path: str = TTY) -> int:
    try:
        return os.open(path, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        raise PresenceError(
            "this action is human-only and needs your interactive terminal; run it yourself, "
            "not through an agent"
        ) from None


def canonical(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def make_challenge(action: str, args: object, repo: str | None, now: float | None = None) -> bytes:
    return canonical(
        {
            "action": action,
            "args_sha256": hashlib.sha256(canonical({"args": args})).hexdigest(),
            "repo": repo or "",
            "host": socket.gethostname(),
            "nonce": secrets.token_hex(32),
            "issued_at": int(time.time() if now is None else now),
        }
    )


def sign(payload: bytes, private_key: Path, namespace: str = NAMESPACE) -> bytes:
    """Sign `payload` with the private key. ssh-keygen reads the payload from stdin and asks for
    the passphrase on the controlling terminal."""
    res = subprocess.run(
        [_ssh_keygen(), "-Y", "sign", "-n", namespace, "-f", str(private_key)],
        input=payload, capture_output=True, env=_isolated_env(), check=False,
    )
    if res.returncode != 0 or b"BEGIN SSH SIGNATURE" not in res.stdout:
        detail = res.stderr.decode("utf-8", "replace").strip().splitlines()
        raise PresenceError(f"signing failed: {detail[-1] if detail else 'no signature'}")
    return res.stdout


def verify(payload: bytes, signature: bytes, anchor: Path, principal: str, namespace: str = NAMESPACE) -> None:
    """Verify `signature` over the exact `payload` bytes against the trust anchor."""
    with tempfile.TemporaryDirectory() as tmp:
        sig = Path(tmp, "payload.sig")
        sig.write_bytes(signature)
        res = subprocess.run(
            [_ssh_keygen(), "-Y", "verify", "-n", namespace, "-I", principal, "-f", str(anchor), "-s", str(sig)],
            input=payload, capture_output=True, env=_isolated_env(), check=False,
        )
    if res.returncode != 0:
        raise PresenceError("the signature does not verify against the trust anchor")


def check_fresh(payload: bytes, now: float | None = None, max_age: int = MAX_AGE) -> dict:
    data = json.loads(payload)
    age = (time.time() if now is None else now) - int(data["issued_at"])
    if age < -5 or age > max_age:
        raise PresenceError(f"the proof is not fresh ({int(age)} s old; at most {max_age} s)")
    return data


def fingerprint(private_key: Path) -> str:
    res = subprocess.run([_ssh_keygen(), "-l", "-f", str(private_key)], capture_output=True, text=True, check=False)
    return res.stdout.split()[1] if res.returncode == 0 and len(res.stdout.split()) > 1 else "unknown"


def append_audit(paths: Paths, event: dict) -> None:
    log = audit_log(paths)
    log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as fh:
        fh.write(json.dumps({"time": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), **event}) + "\n")


@dataclass(frozen=True)
class Proof:
    action: str
    repo: str
    principal: str
    fingerprint: str
    challenge_sha256: str
    signature: bytes = b""  # the verified signature over the challenge (overrides store it)


def require_presence(
    paths: Paths,
    signing_key: str,
    action: str,
    args: object = None,
    repo: str | None = None,
    summary: str = "",
    tty_path: str = TTY,
    namespace: str = NAMESPACE,
    payload: bytes | None = None,
) -> Proof:
    """Run the presence ceremony; return only if the human proved presence. `payload` replaces the
    generated challenge (signed overrides sign their own canonical JSON under another namespace,
    and check its freshness themselves)."""
    anchor = trust_anchor(paths)
    principal = anchor_principal(anchor)
    key = private_key_path(signing_key)
    tty = open_terminal(tty_path)
    try:
        refuse_empty_passphrase(key)
        challenge = payload if payload is not None else make_challenge(action, args, repo)
        digest = hashlib.sha256(challenge).hexdigest()
        lines = [
            "",
            "countersign: human-only action",
            f"  action:  {action}",
            *([f"  details: {summary}"] if summary else []),
            f"  repo:    {repo or '-'}",
            f"  digest:  {digest[:16]}",
            f"  signer:  {principal} ({key})",
            "Enter your signing key passphrase to approve, or press Ctrl-C to cancel.",
            "",
        ]
        os.write(tty, "\n".join(lines).encode())
    finally:
        os.close(tty)
    signature = sign(challenge, key, namespace)
    verify(challenge, signature, anchor, principal, namespace)
    if payload is None:
        check_fresh(challenge)  # callers with their own payload check their own validity window
    proof = Proof(action, repo or "", principal, fingerprint(key), digest, signature)
    append_audit(paths, {"event": "presence", "action": action, "repo": proof.repo,
                         "fingerprint": proof.fingerprint, "challenge_sha256": digest})
    return proof
