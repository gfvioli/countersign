"""Agent identities (design 0002): the manifest flow against a real loopback server, and the
scope / grant / rotate-key / remove commands with GitHub faked."""

from __future__ import annotations

import html
import io
import json
import re
import shutil
import stat
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from countersign import agents, cli, config, github
from countersign.agents import AgentPolicyError, AgentSetupError
from countersign.config import Scope, parse_config

PEM = "-----BEGIN RSA PRIVATE KEY-----\nnot-a-real-key\n-----END RSA PRIVATE KEY-----\n"
AGENT = {"name": "personal", "app_owner": "alice", "app_id": 7, "app_slug": "alice-agent",
         "bot_user_id": 8, "scopes": ["alice/*"]}


class FakeApi:
    def __init__(self, routes: dict) -> None:
        self.routes = routes
        self.calls: list[tuple] = []

    def request(self, method, path, auth, body=None):
        self.calls.append((method, path, auth, body))
        status, data = self.routes.get(f"{method} {path}", (404, {}))
        return github.Response(status, data, {})


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.paths = config.default_paths({"HOME": str(self.home)})
        self.opened: list[str] = []
        self.said: list[str] = []

    def cfg(self, *agents_: dict) -> config.Config:
        return parse_config({"version": 1, "human": {"github_login": "alice", "name": "A", "email": "a@e",
                                                     "signing_key": "/k.pub"}, "agent": list(agents_)})


class ManifestTests(Base):
    def test_manifest_is_least_privilege(self) -> None:
        m = agents.manifest("alice-agent", "alice", "http://127.0.0.1:1/callback")
        self.assertFalse(m["public"])
        self.assertFalse(m["hook_attributes"]["active"])
        self.assertEqual(m["default_events"], [])
        self.assertNotIn("administration", m["default_permissions"])
        self.assertEqual(m["default_permissions"]["contents"], "write")
        self.assertEqual(m["default_permissions"]["actions"], "read")

    def test_new_app_urls(self) -> None:
        self.assertEqual(agents.github_new_app_url("alice", "User", "s"), "https://github.com/settings/apps/new?state=s")
        self.assertEqual(agents.github_new_app_url("acme", "Organization", "s"),
                         "https://github.com/organizations/acme/settings/apps/new?state=s")

    def test_callback_checks(self) -> None:
        self.assertEqual(agents.check_callback({"state": ["s"], "code": ["abc-1_x"]}, "s"), "abc-1_x")
        for params in ({"state": ["t"], "code": ["abc"]}, {"code": ["abc"]}, {"state": ["s"]},
                       {"state": ["s"], "code": ["a/b"]}):
            with self.assertRaises(AgentPolicyError):
                agents.check_callback(params, "s")
        self.assertEqual(agents.code_from_pasted_url("http://127.0.0.1:9/callback?code=xyz&state=s\n", "s"), "xyz")

    def test_loopback_flow_serves_the_form_and_accepts_only_the_matching_state(self) -> None:
        seen: dict = {}

        def browser(url: str) -> None:
            page = urllib.request.urlopen(url, timeout=5).read().decode()
            action = html.unescape(re.search(r'action="([^"]+)"', page).group(1))
            seen["action"] = action
            seen["manifest"] = json.loads(html.unescape(re.search(r'value="([^"]+)"', page).group(1)))
            state = urllib.parse.parse_qs(urllib.parse.urlsplit(action).query)["state"][0]
            callback = seen["manifest"]["redirect_url"]
            with self.assertRaises(urllib.error.HTTPError) as ctx:  # a forged redirect
                urllib.request.urlopen(f"{callback}?code=evil&state=wrong", timeout=5)
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
            urllib.request.urlopen(f"{callback}?code=good123&state={urllib.parse.quote(state)}", timeout=5).read()

        code = agents.run_manifest_flow("acme", "Organization", "acme-agent", open_url=browser, timeout=10,
                                        say=self.said.append)
        self.assertEqual(code, "good123")
        self.assertTrue(seen["action"].startswith("https://github.com/organizations/acme/settings/apps/new?state="))
        self.assertEqual(seen["manifest"]["name"], "acme-agent")
        self.assertTrue(seen["manifest"]["redirect_url"].startswith("http://127.0.0.1:"))

    def test_pasted_redirect_is_accepted_and_timeouts_fail(self) -> None:
        def paste_after_reading_state(url: str) -> None:
            page = urllib.request.urlopen(url, timeout=5).read().decode()
            action = html.unescape(re.search(r'action="([^"]+)"', page).group(1))
            self.state = urllib.parse.parse_qs(urllib.parse.urlsplit(action).query)["state"][0]

        def paste() -> str:
            while not hasattr(self, "state"):
                time.sleep(0.01)
            return f"http://127.0.0.1:1/callback?code=pasted&state={urllib.parse.quote(self.state)}"

        self.assertEqual(agents.run_manifest_flow("alice", "User", "a", open_url=paste_after_reading_state,
                                                  paste=paste, timeout=10, say=self.said.append), "pasted")
        with self.assertRaises(AgentSetupError):
            agents.run_manifest_flow("alice", "User", "a", open_url=lambda u: None, timeout=0.2, say=self.said.append)


class AddAgentTests(Base):
    def api(self, owner: str = "alice") -> FakeApi:
        return FakeApi({
            "POST /app-manifests/good123/conversions": (201, {"id": 42, "slug": "alice-agent", "pem": PEM,
                                                              "owner": {"login": owner}}),
            "GET /users/alice-agent%5Bbot%5D": (200, {"id": 4242}),
        })

    def add(self, cfg=None, api=None, **kw):
        return agents.add_agent(
            self.paths, cfg or self.cfg(), kw.pop("name", "personal"), kw.pop("owner", "alice"),
            api=api or self.api(), gh=lambda *a: {"type": "User"},
            flow=lambda *a, **k: "good123", open_url=self.opened.append, say=self.said.append, **kw)

    def test_creates_the_identity_and_stores_the_key_privately(self) -> None:
        agent = self.add()
        self.assertEqual((agent.app_id, agent.app_slug, agent.bot_user_id), (42, "alice-agent", 4242))
        self.assertEqual(agent.scopes, (Scope("alice", None),))
        key = self.paths.private_key("personal")
        self.assertEqual(key.read_text(), PEM)
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)
        self.assertEqual(config.load_config(self.paths).agent("personal"), agent)
        self.assertEqual(self.opened, ["https://github.com/apps/alice-agent/installations/new"])
        self.assertFalse(any("BEGIN" in line for line in self.said), "the key is never printed")

    def test_refusals_write_nothing(self) -> None:
        cases = [
            ({"name": "Bad Name"}, AgentPolicyError),
            ({"owner": "not an owner"}, AgentPolicyError),
            ({"scopes": ["bob/*"]}, AgentPolicyError),
            ({"cfg": self.cfg(AGENT)}, AgentPolicyError),  # name taken
            ({"api": self.api(owner="mallory")}, AgentSetupError),  # App created under another account
        ]
        for kwargs, error in cases:
            with self.assertRaises(error, msg=str(kwargs)):
                self.add(**kwargs)
            self.assertFalse(self.paths.private_key("personal").exists(), kwargs)
            self.assertFalse(self.paths.config_file.exists(), kwargs)


class ManageTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.base_cfg = self.cfg({**AGENT, "scopes": ["alice/widgets"]})
        config.save_config(self.base_cfg, self.paths)
        config.write_private(self.paths.private_key("personal"), PEM.encode())

    def test_scope_add_and_remove(self) -> None:
        agent = agents.set_scopes(self.paths, self.base_cfg, "personal", ["alice/*", "alice/widgets"], [])
        self.assertEqual([str(s) for s in agent.scopes], ["alice/widgets", "alice/*"])
        agent = agents.set_scopes(self.paths, config.load_config(self.paths), "personal", [], ["alice/widgets"])
        self.assertEqual([str(s) for s in agent.scopes], ["alice/*"])
        for add, rm in ((["bob/*"], []), (["al*ce/x"], []), ([], ["alice/gadgets"])):
            with self.assertRaises(AgentPolicyError):
                agents.set_scopes(self.paths, config.load_config(self.paths), "personal", add, rm)
        with self.assertRaises(AgentPolicyError):
            agents.set_scopes(self.paths, self.base_cfg, "nobody", ["alice/*"], [])

    def test_grant_extends_the_installation_then_the_scopes(self) -> None:
        calls: list[tuple] = []

        def gh(*args):
            calls.append(args)
            return 99 if args[1] == "repos/alice/gadgets" else {}

        insts = [github.Installation("alice", "selected", ("alice/widgets",), 5)]
        with mock.patch.object(github, "list_installations", return_value=insts):
            agent = agents.grant(self.paths, self.base_cfg, "personal", "alice/gadgets", gh=gh,
                                 open_url=self.opened.append, say=self.said.append)
        self.assertIn(("api", "-X", "PUT", "user/installations/5/repositories/99"), calls)
        self.assertIn(Scope("alice", "gadgets"), agent.scopes)
        self.assertEqual(self.opened, [])

    def test_grant_falls_back_to_the_settings_page_and_refuses_other_owners(self) -> None:
        def gh(*args):
            if args[:3] == ("api", "-X", "PUT"):
                raise AgentSetupError("403")
            return 99

        insts = [github.Installation("alice", "selected", (), 5)]
        with mock.patch.object(github, "list_installations", return_value=insts):
            agents.grant(self.paths, self.base_cfg, "personal", "alice/gadgets", gh=gh,
                         open_url=self.opened.append, say=self.said.append)
            self.assertEqual(self.opened, ["https://github.com/settings/installations/5"])
            with self.assertRaises(AgentPolicyError):
                agents.grant(self.paths, self.base_cfg, "personal", "bob/x", gh=gh, open_url=self.opened.append)
        with mock.patch.object(github, "list_installations", return_value=[]):
            with self.assertRaises(AgentSetupError):
                agents.grant(self.paths, self.base_cfg, "personal", "alice/gadgets", gh=gh,
                             open_url=self.opened.append, say=self.said.append)

    def test_rotate_key_verifies_the_new_key_before_replacing(self) -> None:
        self.assertFalse(agents.rotate_key(self.paths, self.base_cfg, "personal", None,
                                           open_url=self.opened.append, say=self.said.append))
        self.assertEqual(self.opened, ["https://github.com/settings/apps/alice-agent"])

        download = self.home / "Downloads" / "alice-agent.pem"
        download.parent.mkdir()
        download.write_text("NEW KEY\n")
        cache = self.paths.token_cache_dir / "personal" / "alice__widgets"
        cache.parent.mkdir(parents=True)
        cache.write_text("9999999999 ghs_old\n")
        with mock.patch.object(github, "app_jwt", return_value="jwt"):
            wrong = FakeApi({"GET /app": (200, {"id": 1})})
            with self.assertRaises(AgentPolicyError):
                agents.rotate_key(self.paths, self.base_cfg, "personal", str(download), api=wrong, say=self.said.append)
            self.assertEqual(self.paths.private_key("personal").read_text(), PEM)
            right = FakeApi({"GET /app": (200, {"id": 7})})
            self.assertTrue(agents.rotate_key(self.paths, self.base_cfg, "personal", str(download), api=right,
                                              say=self.said.append))
        self.assertEqual(self.paths.private_key("personal").read_text(), "NEW KEY\n")
        self.assertEqual(stat.S_IMODE(self.paths.private_key("personal").stat().st_mode), 0o600)
        self.assertFalse(download.exists())
        self.assertFalse(cache.exists())

    def test_remove_forgets_the_identity_and_its_secrets(self) -> None:
        agents.remove(self.paths, self.base_cfg, "personal", say=self.said.append)
        self.assertEqual(config.load_config(self.paths).agents, ())
        self.assertFalse(self.paths.private_key("personal").parent.exists())


class CliTests(Base):
    def setUp(self) -> None:
        super().setUp()
        import os

        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        patcher = mock.patch.dict("os.environ", {**env, "HOME": str(self.home)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        config.save_config(self.cfg(AGENT), self.paths)

    def run_cli(self, *argv: str) -> int:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(list(argv))

    def test_every_agent_command_needs_presence_first(self) -> None:
        for argv in (("identity", "add", "agent", "ci", "--owner", "alice"),
                     ("identity", "scope", "add", "personal", "alice/x"),
                     ("identity", "grant", "personal", "alice/x"),
                     ("identity", "rotate-key", "personal"),
                     ("identity", "remove", "personal")):
            with mock.patch.object(cli, "require_human", return_value=(None, 3)) as req, \
                    mock.patch.object(agents, "add_agent") as add, mock.patch.object(github, "list_installations") as li:
                self.assertEqual(self.run_cli(*argv), 3, argv)
            req.assert_called_once()
            add.assert_not_called()
            li.assert_not_called()
        self.assertEqual(config.load_config(self.paths), self.cfg(AGENT))

    def test_scope_with_presence_changes_the_config(self) -> None:
        with mock.patch.object(cli, "require_human", return_value=(object(), 0)):
            self.assertEqual(self.run_cli("identity", "scope", "add", "personal", "alice/widgets"), 0)
            self.assertEqual(self.run_cli("identity", "scope", "add", "personal", "bob/x"), 3)
        self.assertIn(Scope("alice", "widgets"), config.load_config(self.paths).agent("personal").scopes)


if __name__ == "__main__":
    unittest.main()
