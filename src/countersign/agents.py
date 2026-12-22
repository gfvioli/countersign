"""Agent identities: `countersign identity add agent | scope | grant | rotate-key | remove`
(design 0002, "Onboarding an agent" and "Scopes vs. installations"). All are human-only.

`add agent` uses GitHub's App manifest flow, so nobody copies IDs or key files by hand:
a loopback server on 127.0.0.1 serves a page that auto-submits a least-privilege manifest to GitHub
(user or organization owner), GitHub redirects back with a one-time `code` (checked against a
random `state`), and the code is converted into the App's ID, slug and private key. The key goes
straight to `credentials/<name>/private-key.pem` (0600) and is never printed.
"""

from __future__ import annotations

import html
import json
import queue
import secrets
import shutil
import subprocess
import threading
import urllib.parse
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from countersign import config as cs_config
from countersign import github as cs_github

PERMISSIONS = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "workflows": "write",
    "actions": "read",
    "checks": "read",
    "statuses": "read",
    "metadata": "read",
}  # no `administration` (design 0002, 0004 R17)
CALLBACK_TIMEOUT = 15 * 60


class AgentSetupError(Exception):
    """Setup could not complete (exit code 1)."""


class AgentPolicyError(Exception):
    """Refused by policy: bad scope, unknown agent, state mismatch (exit code 3)."""


# --- The human's own GitHub login (gh) ---------------------------------------------------------


def gh_json(*args: str) -> object:
    exe = shutil.which("gh")
    if not exe:
        raise AgentSetupError("the GitHub CLI (gh) is required: https://cli.github.com")
    res = subprocess.run([exe, *args], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise AgentSetupError(f"gh {' '.join(args[:3])} failed: {res.stderr.strip() or res.returncode}")
    return json.loads(res.stdout) if res.stdout.strip() else {}


def owner_kind(owner: str, gh: Callable[..., object] = gh_json) -> str:
    """'User' or 'Organization'."""
    data = gh("api", f"users/{owner}")
    kind = data.get("type") if isinstance(data, dict) else None
    if kind not in ("User", "Organization"):
        raise AgentSetupError(f"GitHub account {owner!r} not found")
    return kind


# --- Manifest flow ----------------------------------------------------------------------------


def manifest(app_name: str, owner: str, redirect_url: str) -> dict:
    home = f"https://github.com/{owner}"
    return {
        "name": app_name,
        "url": home,
        "description": f"Agent identity for {owner}, managed by countersign. Agents propose; humans approve.",
        "public": False,
        "hook_attributes": {"url": home, "active": False},
        "redirect_url": redirect_url,
        "default_events": [],
        "default_permissions": dict(PERMISSIONS),
    }


def github_new_app_url(owner: str, kind: str, state: str) -> str:
    q = urllib.parse.urlencode({"state": state})
    if kind == "Organization":
        return f"https://github.com/organizations/{owner}/settings/apps/new?{q}"
    return f"https://github.com/settings/apps/new?{q}"


class _Callback(BaseHTTPRequestHandler):
    server: _ManifestServer

    def log_message(self, *args: object) -> None:  # quiet
        pass

    def _send(self, status: int, body: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/start":
            form = html.escape(json.dumps(self.server.manifest))
            self._send(200, (
                "<!doctype html><title>countersign</title><p>Opening GitHub&hellip;</p>"
                f'<form id="f" method="post" action="{html.escape(self.server.github_url)}">'
                f'<input type="hidden" name="manifest" value="{form}"></form>'
                '<script>document.getElementById("f").submit()</script>'
            ))
        elif url.path == "/callback":
            params = urllib.parse.parse_qs(url.query)
            try:
                code = check_callback(params, self.server.state)
            except AgentPolicyError as exc:
                self._send(400, f"<!doctype html><p>{html.escape(str(exc))}</p>")
                return
            self._send(200, "<!doctype html><p>Done. Return to your terminal.</p>")
            self.server.results.put(code)
        else:
            self._send(404, "<!doctype html><p>not found</p>")


class _ManifestServer(HTTPServer):
    def __init__(self, state: str) -> None:
        super().__init__(("127.0.0.1", 0), _Callback)
        self.state = state
        self.results: queue.Queue[str] = queue.Queue()
        self.manifest: dict = {}
        self.github_url = ""

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


def check_callback(params: dict[str, list[str]], state: str) -> str:
    got_state = (params.get("state") or [""])[0]
    code = (params.get("code") or [""])[0]
    if not secrets.compare_digest(got_state, state):
        raise AgentPolicyError("state mismatch: this redirect was not started by this countersign run")
    if not code or not all(c.isalnum() or c in "-_" for c in code):
        raise AgentPolicyError("the redirect carries no valid code")
    return code


def code_from_pasted_url(text: str, state: str) -> str:
    """Headless fallback: the human pastes the URL the browser was redirected to."""
    url = urllib.parse.urlsplit(text.strip())
    return check_callback(urllib.parse.parse_qs(url.query), state)


@dataclass(frozen=True)
class NewApp:
    app_id: int
    slug: str
    owner: str
    pem: str


def convert(code: str, api: cs_github.GitHubApi) -> NewApp:
    resp = api.request("POST", f"/app-manifests/{code}/conversions", None)
    data = resp.data if isinstance(resp.data, dict) else {}
    if resp.status != 201 or not data.get("pem"):
        raise AgentSetupError(f"GitHub did not convert the manifest code (HTTP {resp.status})")
    return NewApp(int(data["id"]), str(data["slug"]), str((data.get("owner") or {}).get("login", "")), str(data["pem"]))


def bot_user_id(slug: str, api: cs_github.GitHubApi) -> int:
    resp = api.request("GET", f"/users/{urllib.parse.quote(slug)}%5Bbot%5D", None)
    if resp.status != 200 or not isinstance(resp.data, dict) or "id" not in resp.data:
        raise AgentSetupError(f"could not look up the bot user {slug}[bot] (HTTP {resp.status})")
    return int(resp.data["id"])


def run_manifest_flow(
    owner: str,
    kind: str,
    app_name: str,
    open_url: Callable[[str], object] = webbrowser.open,
    paste: Callable[[], str] | None = None,
    timeout: float = CALLBACK_TIMEOUT,
    say: Callable[[str], object] = print,
) -> str:
    """Return the one-time manifest code, from the loopback callback or a pasted redirect URL."""
    state = secrets.token_urlsafe(32)
    server = _ManifestServer(state)
    server.manifest = manifest(app_name, owner, f"{server.base}/callback")
    server.github_url = github_new_app_url(owner, kind, state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        start = f"{server.base}/start"
        say(f"Opening {start} to create the GitHub App {app_name!r} for {owner}.")
        say("Review the permissions on GitHub and click 'Create GitHub App'.")
        say("If no browser opens on this machine, open that URL in one, then paste the address it redirects to.")
        open_url(start)
        if paste is not None:
            def read_paste() -> None:
                try:
                    server.results.put(code_from_pasted_url(paste(), state))
                except (AgentPolicyError, OSError, EOFError) as exc:
                    say(f"pasted URL rejected: {exc}")
            threading.Thread(target=read_paste, daemon=True).start()
        try:
            return server.results.get(timeout=timeout)
        except queue.Empty:
            raise AgentSetupError("timed out waiting for GitHub to redirect back") from None
    finally:
        server.shutdown()
        server.server_close()


# --- Config edits ------------------------------------------------------------------------------


def _with_agent(cfg: cs_config.Config, agent: cs_config.Agent) -> cs_config.Config:
    agents = [a for a in cfg.agents if a.name != agent.name]
    return replace(cfg, agents=(*agents, agent))


def _get(cfg: cs_config.Config, name: str) -> cs_config.Agent:
    try:
        return cfg.agent(name)
    except cs_config.ConfigError as exc:
        raise AgentPolicyError(str(exc)) from None


def parse_scopes(agent_owner: str, scopes: list[str]) -> tuple[cs_config.Scope, ...]:
    parsed = []
    for text in scopes:
        try:
            scope = cs_config.Scope.parse(text)
        except cs_config.ConfigError as exc:
            raise AgentPolicyError(str(exc)) from None
        if scope.owner.lower() != agent_owner.lower():
            raise AgentPolicyError(f"scope {scope} is outside the App owner {agent_owner!r}")
        parsed.append(scope)
    return tuple(dict.fromkeys(parsed))


def add_agent(
    paths: cs_config.Paths,
    cfg: cs_config.Config,
    name: str,
    owner: str,
    app_name: str | None = None,
    scopes: list[str] | None = None,
    api: cs_github.GitHubApi | None = None,
    gh: Callable[..., object] = gh_json,
    flow: Callable[..., str] = run_manifest_flow,
    open_url: Callable[[str], object] = webbrowser.open,
    paste: Callable[[], str] | None = None,
    say: Callable[[str], object] = print,
) -> cs_config.Agent:
    if not cs_config.AGENT_NAME_RE.match(name):
        raise AgentPolicyError("agent names are lowercase letters, digits, '-' or '_'")
    if not cs_config.OWNER_RE.match(owner):
        raise AgentPolicyError(f"invalid GitHub owner {owner!r}")
    if any(a.name == name for a in cfg.agents):
        raise AgentPolicyError(f"an agent named {name!r} already exists")
    key_path = paths.private_key(name)
    if key_path.exists():
        raise AgentPolicyError(f"{key_path} already exists; remove it deliberately or pick another name")
    parsed = parse_scopes(owner, scopes or [f"{owner}/*"])
    api = api or cs_github.GitHubApi()
    kind = owner_kind(owner, gh)

    code = flow(owner, kind, app_name or f"{owner}-agent", open_url=open_url, paste=paste, say=say)
    app = convert(code, api)
    if app.owner and app.owner.lower() != owner.lower():
        raise AgentSetupError(f"GitHub created the App under {app.owner!r}, not {owner!r}")
    cs_config.write_private(key_path, app.pem.encode())
    agent = cs_config.Agent(name, owner, app.app_id, app.slug, bot_user_id(app.slug, api), parsed)
    cs_config.save_config(_with_agent(cfg, agent), paths)
    install = f"https://github.com/apps/{app.slug}/installations/new"
    say(f"Created {app.slug} (App ID {app.app_id}); it commits as {agent.git_name}.")
    say(f"Now choose the repositories it may use: {install}")
    open_url(install)
    return agent


def set_scopes(paths: cs_config.Paths, cfg: cs_config.Config, name: str, add: list[str], remove: list[str]) -> cs_config.Agent:
    agent = _get(cfg, name)
    to_add = parse_scopes(agent.app_owner, add)
    to_remove = set(parse_scopes(agent.app_owner, remove))
    missing = [str(s) for s in to_remove if s not in agent.scopes]
    if missing:
        raise AgentPolicyError(f"{name} has no scope {', '.join(missing)}")
    scopes = tuple(dict.fromkeys(s for s in (*agent.scopes, *to_add) if s not in to_remove))
    updated = replace(agent, scopes=scopes)
    cs_config.save_config(_with_agent(cfg, updated), paths)
    return updated


def grant(
    paths: cs_config.Paths,
    cfg: cs_config.Config,
    name: str,
    repo: str,
    api: cs_github.GitHubApi | None = None,
    gh: Callable[..., object] = gh_json,
    open_url: Callable[[str], object] = webbrowser.open,
    say: Callable[[str], object] = print,
) -> cs_config.Agent:
    """Add `repo` to the App's installation (with the human's gh login), then to the scopes."""
    from countersign.identity import parse_repo_arg

    agent = _get(cfg, name)
    try:
        target = parse_repo_arg(repo)
    except Exception as exc:  # noqa: BLE001 - TargetError
        raise AgentPolicyError(str(exc)) from None
    parse_scopes(agent.app_owner, [str(target)])
    installations = cs_github.list_installations(paths, agent, api)
    inst = next((i for i in installations if i.account.lower() == target.owner.lower()), None)
    if inst is None:
        url = f"https://github.com/apps/{agent.app_slug}/installations/new"
        say(f"{agent.app_slug} is not installed on {target.owner}; install it there: {url}")
        open_url(url)
        raise AgentSetupError(f"{agent.app_slug} is not installed on {target.owner}")
    if inst.repository_selection != "all" and str(target).lower() not in {r.lower() for r in inst.repositories}:
        repo_id = gh("api", f"repos/{target}", "--jq", ".id")
        try:
            gh("api", "-X", "PUT", f"user/installations/{inst.id}/repositories/{repo_id}")
            say(f"Added {target} to the {agent.app_slug} installation.")
        except AgentSetupError:
            url = (f"https://github.com/organizations/{target.owner}/settings/installations/{inst.id}"
                   if target.owner.lower() != (cfg.human.github_login.lower() if cfg.human else "")
                   else f"https://github.com/settings/installations/{inst.id}")
            say(f"Could not extend the installation with your gh login; add {target} here: {url}")
            open_url(url)
    covered = any(s.matches(target.owner, target.repo) for s in agent.scopes)
    return agent if covered else set_scopes(paths, cfg, name, [str(target)], [])


def rotate_key(
    paths: cs_config.Paths,
    cfg: cs_config.Config,
    name: str,
    new_key: str | None,
    api: cs_github.GitHubApi | None = None,
    open_url: Callable[[str], object] = webbrowser.open,
    say: Callable[[str], object] = print,
) -> bool:
    """GitHub has no API to create App keys: without `new_key`, open the App's settings page to
    generate one; with it, verify the downloaded key authenticates as this App, then move it into
    the credentials root. Returns True when the key was replaced."""
    agent = _get(cfg, name)
    if not new_key:
        url = f"https://github.com/settings/apps/{agent.app_slug}" if cfg.human and \
            cfg.human.github_login.lower() == agent.app_owner.lower() else \
            f"https://github.com/organizations/{agent.app_owner}/settings/apps/{agent.app_slug}"
        say(f"Generate a new private key under 'Private keys' at {url},")
        say(f"then run: countersign identity rotate-key {name} --from <downloaded .pem>")
        open_url(url)
        return False
    src = Path(new_key).expanduser()
    if not src.is_file():
        raise AgentSetupError(f"{src} not found")
    jwt = cs_github.app_jwt(agent, src)
    resp = (api or cs_github.GitHubApi()).request("GET", "/app", jwt)
    if resp.status != 200 or not isinstance(resp.data, dict) or resp.data.get("id") != agent.app_id:
        raise AgentPolicyError(f"{src} does not authenticate as {agent.app_slug} (App ID {agent.app_id})")
    cs_config.write_private(paths.private_key(name), src.read_bytes())
    src.unlink()
    shutil.rmtree(paths.token_cache_dir / name, ignore_errors=True)
    say(f"Replaced the key of {agent.app_slug} and removed {src}. Delete the old key on GitHub's settings page.")
    return True


def remove(paths: cs_config.Paths, cfg: cs_config.Config, name: str, say: Callable[[str], object] = print) -> None:
    agent = _get(cfg, name)
    cs_config.save_config(replace(cfg, agents=tuple(a for a in cfg.agents if a.name != name)), paths)
    shutil.rmtree(paths.credentials_dir / name, ignore_errors=True)
    shutil.rmtree(paths.token_cache_dir / name, ignore_errors=True)
    say(f"Removed {name}: its config entry, private key and cached tokens.")
    say(f"The App itself still exists; uninstall or delete it on GitHub ({agent.app_slug}).")
