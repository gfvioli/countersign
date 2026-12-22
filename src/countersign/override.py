"""Signed guard overrides: the safe "disable the guard for a while" (ADR 0005, design 0005).

`countersign override <rule> --for 30m --reason "..."` (human-only) signs canonical JSON
{rule, repo, not_before, not_after, reason, nonce, created_by} with the human's passphrase-protected
key under the `countersign-override` namespace, in one presence ceremony, and stores
{payload_bytes, signature} in `~/.local/state/countersign/overrides/<id>.json`. The guard honours a
matching, unexpired override for that rule and repository (see guard.py), and logs each use.

The file format is shared with ledge-rs's clean-room lock (tools/clean-room/lock.py), so either
tool reads the other's overrides. Agents cannot create overrides (no passphrase), cannot extend them
(`not_after` is signed), and cannot reuse them elsewhere (rule and repo are signed); anyone may
revoke one, which only makes the guard stricter.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from countersign import config as cs_config
from countersign import presence

NAMESPACE = "countersign-override"
MAX_SECONDS = 8 * 3600
FRESH_SECONDS = 120
# Never overridable (design 0005): credentials, guard self-protection (until #32 decides otherwise)
# and the human-only command rule. The guard enforces the same list.
NEVER = ("no-secret-key-access", "no-guard-tampering", "human-only-command")
_RULE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_DURATION_RE = re.compile(r"^(\d+)\s*([smh])$")


class OverrideError(Exception):
    """The override cannot be created as requested (exit code 3)."""


def overrides_dir(paths: cs_config.Paths) -> Path:
    return paths.state_dir / "overrides"


def utc_text(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: str) -> float:
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC).timestamp()


def canonical(payload: dict) -> bytes:
    """The exact bytes signed and stored (identical to ledge-rs's lock.py)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def parse_duration(text: str) -> int:
    m = _DURATION_RE.match(text.strip())
    if not m:
        raise OverrideError(f"--for {text!r}: use e.g. 30m, 2h, 90s")
    seconds = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]
    if not 0 < seconds <= MAX_SECONDS:
        raise OverrideError(f"--for must be between 1 s and {MAX_SECONDS // 3600} h")
    return seconds


def make_payload(rule: str, repo: str, seconds: int, reason: str, principal: str,
                 now: dt.datetime | None = None) -> dict:
    if rule in NEVER:
        raise OverrideError(f"{rule} can never be overridden (design 0005)")
    if not _RULE_RE.match(rule):
        raise OverrideError(f"invalid rule id {rule!r}")
    if not reason.strip():
        raise OverrideError("--reason is required: it is the record of why the guard was relaxed")
    if repo != "*" and not re.match(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$", repo):
        raise OverrideError(f"invalid repository {repo!r}")
    start = (now or dt.datetime.now(dt.UTC)).replace(microsecond=0)
    return {
        "created_by": principal,
        "nonce": secrets.token_hex(32),
        "not_after": utc_text(start + dt.timedelta(seconds=seconds)),
        "not_before": utc_text(start),
        "reason": reason.strip(),
        "repo": repo,
        "rule": rule,
    }


def write_override(paths: cs_config.Paths, payload_bytes: bytes, signature: bytes) -> str:
    folder = overrides_dir(paths)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    oid = hashlib.sha256(payload_bytes).hexdigest()[:16]
    fd = os.open(folder / f"{oid}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"payload_bytes": payload_bytes.decode("utf-8"), "signature": signature.decode("ascii")}, fh)
    return oid


def create(paths: cs_config.Paths, signing_key: str, rule: str, repo: str, duration: str, reason: str,
           tty_path: str = presence.TTY) -> tuple[str, dict]:
    """One presence ceremony that signs the override itself; returns (id, payload)."""
    principal = presence.anchor_principal(presence.trust_anchor(paths))
    payload = make_payload(rule, repo, parse_duration(duration), reason, principal)
    payload_bytes = canonical(payload)
    proof = presence.require_presence(
        paths, signing_key, f"override {rule}", None, repo,
        f"until {payload['not_after']}: {payload['reason']}", tty_path=tty_path,
        namespace=NAMESPACE, payload=payload_bytes,
    )
    # The ceremony verified the signature against the trust anchor; the override must also be
    # fresh, so a signature produced long after the payload was built is refused.
    if dt.datetime.now(dt.UTC).timestamp() - parse_utc(payload["not_before"]) > FRESH_SECONDS:
        raise OverrideError(f"the signature took more than {FRESH_SECONDS} s; nothing was overridden")
    oid = write_override(paths, payload_bytes, proof.signature)
    presence.append_audit(paths, {"event": "override.created", "id": oid, "rule": rule, "repo": repo,
                                  "not_after": payload["not_after"], "reason": payload["reason"]})
    return oid, payload


@dataclass(frozen=True)
class Override:
    id: str
    payload: dict
    status: str  # "active", "expired", "not yet valid", "invalid"


def load_all(paths: cs_config.Paths, now: float | None = None) -> list[Override]:
    now = dt.datetime.now(dt.UTC).timestamp() if now is None else now
    out = []
    folder = overrides_dir(paths)
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            payload = json.loads(json.loads(f.read_text(encoding="utf-8"))["payload_bytes"])
            start, end = parse_utc(payload["not_before"]), parse_utc(payload["not_after"])
            status = "active" if start <= now < end else "expired" if now >= end else "not yet valid"
        except (OSError, ValueError, KeyError, TypeError):
            payload, status = {}, "invalid"
        out.append(Override(f.stem, payload, status))
    return out


def revoke(paths: cs_config.Paths, oid: str) -> bool:
    if not re.match(r"^[0-9a-f]{16}$", oid):
        raise OverrideError(f"invalid override id {oid!r}")
    path = overrides_dir(paths) / f"{oid}.json"
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    presence.append_audit(paths, {"event": "override.revoked", "id": oid})
    return True
