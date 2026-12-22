"""GitHub App authentication: App JWTs, per-repository installation tokens and their cache
(design 0002, "Tokens").

- The JWT is RS256-signed by `openssl dgst -sha256 -sign <key>`, with the signing input on stdin,
  so the package stays free of third-party crypto and key material never reaches argv, logs or
  tracebacks. The private key is only ever read by openssl.
- Installation tokens are requested with `repositories: [repo]`, so each works on one repository.
- Cached tokens are written atomically into a 0700 directory, as 0600 files created exclusively.
- The API base URL is a constructor argument only (tests); there is deliberately no environment
  override, which would let anything that sets the environment receive a signed App JWT.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from countersign.config import Agent, Paths
from countersign.identity import Target

API = "https://api.github.com"
JWT_LIFETIME = 9 * 60
JWT_BACKDATE = 60
TOKEN_REFRESH_MARGIN = 5 * 60
TOKEN_FAILED = "countersign-token-failed"


class GitHubError(Exception):
    """An operational failure talking to GitHub or using credentials (exit code 1)."""


class NotInstalled(GitHubError):
    """The App has no installation on the repository (exit code 3, policy refusal)."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def app_jwt(agent: Agent, key_path: Path, now: float | None = None) -> str:
    if not key_path.is_file():
        raise GitHubError(
            f"no private key for agent {agent.name!r} (expected {key_path}); "
            "a human sets it up with `countersign identity add agent` or `countersign identity import`"
        )
    openssl = shutil.which("openssl")
    if not openssl:
        raise GitHubError("openssl is required to sign GitHub App JWTs but was not found on PATH")
    issued = int(now if now is not None else time.time()) - JWT_BACKDATE
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(
        json.dumps(
            {"iat": issued, "exp": issued + JWT_BACKDATE + JWT_LIFETIME, "iss": str(agent.app_id)},
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    res = subprocess.run(
        [openssl, "dgst", "-sha256", "-sign", str(key_path)],
        input=signing_input,
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        # openssl's stderr names the problem (e.g. an unreadable or non-RSA key) without key bytes.
        detail = res.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
        raise GitHubError(f"openssl could not sign the App JWT for {agent.name!r}: {' '.join(detail)}")
    return f"{header}.{payload}.{_b64url(res.stdout)}"


Opener = Callable[[urllib.request.Request], object]


@dataclass
class Response:
    status: int
    data: object
    headers: dict[str, str]


class GitHubApi:
    def __init__(self, base: str = API, opener: Opener | None = None, timeout: float = 30) -> None:
        self.base = base.rstrip("/")
        self.timeout = timeout
        self._open = opener or (lambda req: urllib.request.urlopen(req, timeout=self.timeout))

    def request(self, method: str, path: str, auth: str | None, body: object | None = None) -> Response:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            method=method,
            headers={
                **({"Authorization": f"Bearer {auth}"} if auth else {}),
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "countersign",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        try:
            with self._open(req) as resp:  # type: ignore[attr-defined]
                raw = resp.read()
                return Response(resp.status, json.loads(raw) if raw else {}, dict(resp.headers))
        except urllib.error.HTTPError as exc:
            with exc:
                raw = exc.read() or b"{}"
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {}
            return Response(exc.code, payload, dict(exc.headers or {}))
        except urllib.error.URLError as exc:
            raise GitHubError(f"cannot reach {self.base}: {exc.reason}") from None


def _api_error(resp: Response, what: str) -> GitHubError:
    message = resp.data.get("message", "") if isinstance(resp.data, dict) else ""
    if resp.status == 401:
        return GitHubError(
            f"{what}: GitHub rejected the App JWT (401 {message}). Check the machine clock, or a human "
            "rotates the key with `countersign identity rotate-key`"
        )
    if resp.status in (403, 429) and (resp.headers.get("X-RateLimit-Remaining") == "0" or resp.status == 429):
        reset = resp.headers.get("X-RateLimit-Reset", "")
        when = dt.datetime.fromtimestamp(int(reset), dt.UTC).isoformat() if reset.isdigit() else "later"
        return GitHubError(f"{what}: GitHub rate limit reached; it resets at {when}")
    return GitHubError(f"{what}: HTTP {resp.status} {message}".rstrip())


@dataclass(frozen=True)
class Token:
    value: str
    expires_at: int  # epoch seconds


def _parse_expiry(text: str) -> int:
    return int(dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


# --- Cache ------------------------------------------------------------------------------------


def _cache_file(paths: Paths, agent: Agent, target: Target) -> Path:
    return paths.token_cache_dir / agent.name / target.cache_key


def read_cached(paths: Paths, agent: Agent, target: Target, now: float | None = None) -> Token | None:
    """A cached token with more than the refresh margin left; anything unreadable is ignored."""
    try:
        expiry_text, value = _cache_file(paths, agent, target).read_text().split(" ", 1)
        token = Token(value.strip(), int(expiry_text))
    except (OSError, ValueError):
        return None
    now = time.time() if now is None else now
    if not token.value or token.expires_at - TOKEN_REFRESH_MARGIN <= now:
        return None
    return token


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def write_cached(paths: Paths, agent: Agent, target: Target, token: Token) -> None:
    """Atomic: an exclusive 0600 temporary file in the 0700 directory, then rename. Concurrent
    writers are harmless; the last rename wins."""
    final = _cache_file(paths, agent, target)
    _private_dir(paths.token_cache_dir)
    _private_dir(final.parent)
    tmp = final.parent / f".{final.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{token.expires_at} {token.value}\n")
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# --- Tokens -----------------------------------------------------------------------------------


def mint_token(paths: Paths, agent: Agent, target: Target, api: GitHubApi, now: float | None = None) -> Token:
    jwt = app_jwt(agent, paths.private_key(agent.name), now)
    resp = api.request("GET", f"/repos/{target.owner}/{target.repo}/installation", jwt)
    if resp.status == 404:
        raise NotInstalled(
            f"{agent.app_slug} is not installed on {target}; "
            f"a human adds it with `countersign identity grant {agent.name} {target}`"
        )
    if resp.status != 200 or not isinstance(resp.data, dict) or "id" not in resp.data:
        raise _api_error(resp, f"looking up the {agent.app_slug} installation on {target}")
    installation = resp.data["id"]
    resp = api.request(
        "POST", f"/app/installations/{installation}/access_tokens", jwt, {"repositories": [target.repo]}
    )
    if resp.status != 201 or not isinstance(resp.data, dict) or not resp.data.get("token"):
        raise _api_error(resp, f"minting an installation token for {target}")
    try:
        return Token(str(resp.data["token"]), _parse_expiry(str(resp.data["expires_at"])))
    except (KeyError, ValueError):
        raise GitHubError("GitHub returned a token without a valid expires_at") from None


def get_token(paths: Paths, agent: Agent, target: Target, api: GitHubApi | None = None) -> Token:
    cached = read_cached(paths, agent, target)
    if cached:
        return cached
    token = mint_token(paths, agent, target, api or GitHubApi())
    try:
        write_cached(paths, agent, target, token)
    except OSError:
        pass  # an unwritable cache only costs a fresh mint next time
    return token


# --- Installations (for `identity list`) ------------------------------------------------------


@dataclass(frozen=True)
class Installation:
    account: str
    repository_selection: str  # "all" or "selected"
    repositories: tuple[str, ...]  # full names, for "selected"; empty for "all"
    id: int = 0


def list_installations(paths: Paths, agent: Agent, api: GitHubApi | None = None) -> list[Installation]:
    api = api or GitHubApi()
    jwt = app_jwt(agent, paths.private_key(agent.name))
    resp = api.request("GET", "/app/installations?per_page=100", jwt)
    if resp.status != 200 or not isinstance(resp.data, list):
        raise _api_error(resp, f"listing installations of {agent.app_slug}")
    result: list[Installation] = []
    for inst in resp.data:
        account = str((inst.get("account") or {}).get("login", "?"))
        selection = str(inst.get("repository_selection", "selected"))
        repos: tuple[str, ...] = ()
        if selection != "all":
            tok = api.request("POST", f"/app/installations/{inst['id']}/access_tokens", jwt, {})
            if tok.status != 201 or not isinstance(tok.data, dict):
                raise _api_error(tok, f"reading the repositories of the {account} installation")
            names: list[str] = []
            for page in range(1, 11):  # bounded: at most 1,000 repositories per installation
                r = api.request("GET", f"/installation/repositories?per_page=100&page={page}", tok.data["token"])
                if r.status != 200 or not isinstance(r.data, dict):
                    raise _api_error(r, f"reading the repositories of the {account} installation")
                batch = [str(x.get("full_name")) for x in r.data.get("repositories", [])]
                names.extend(batch)
                if len(batch) < 100:
                    break
            repos = tuple(sorted(names, key=str.lower))
        result.append(Installation(account, selection, repos, int(inst.get("id", 0))))
    return result
