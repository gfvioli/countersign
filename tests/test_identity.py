"""Identity config, resolution, App JWTs, installation tokens and the `identity list` / `token` /
`exec` commands (design 0002). GitHub is faked; JWT signatures are verified with a real key."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from countersign import cli, config, github, identity
from countersign.config import ConfigError, Scope, parse_config
from countersign.identity import ResolveError, Target, TargetError

AGENT = {
    "name": "personal", "app_owner": "alice", "app_id": 1000003, "app_slug": "alice-agent",
    "bot_user_id": 1000004, "scopes": ["alice/*"],
}


def cfg(*agents: dict) -> config.Config:
    return parse_config({"version": 1, "agent": list(agents)})


class ConfigTests(unittest.TestCase):
    def test_parses_identities_and_derives_the_bot_git_identity(self) -> None:
        c = parse_config({
            "version": 1,
            "human": {"github_login": "alice", "name": "Alice Example",
                      "email": "1000002+alice@users.noreply.github.com", "signing_key": "~/k.pub"},
            "agent": [AGENT],
        })
        a = c.agent("personal")
        self.assertEqual(a.git_name, "alice-agent[bot]")
        self.assertEqual(a.git_email, "1000004+alice-agent[bot]@users.noreply.github.com")
        self.assertEqual(c.human.github_login, "alice")

    def test_rejects_invalid_configs(self) -> None:
        bad = [
            ({"version": 2}, "version"),
            ({"version": 1, "agent": [{**AGENT, "scopes": ["alice/*/x"]}]}, "invalid scope"),
            ({"version": 1, "agent": [{**AGENT, "scopes": ["*/*"]}]}, "invalid scope"),
            ({"version": 1, "agent": [{**AGENT, "scopes": ["alice/wid*"]}]}, "invalid scope"),
            ({"version": 1, "agent": [{**AGENT, "scopes": ["bob/*"]}]}, "outside app_owner"),
            ({"version": 1, "agent": [AGENT, AGENT]}, "duplicate"),
            ({"version": 1, "agent": [{**AGENT, "name": "../x"}]}, "name must be"),
            ({"version": 1, "agent": [{**AGENT, "app_id": "1"}]}, "app_id"),
            ({"version": 1, "agent": [{**AGENT, "app_slug": ""}]}, "app_slug"),
            ({"version": 1, "human": {"github_login": "alice"}}, "[human]"),
        ]
        for data, needle in bad:
            with self.assertRaises(ConfigError, msg=str(data)) as ctx:
                parse_config(data)
            self.assertIn(needle, str(ctx.exception))

    def test_scope_owner_comparison_is_case_insensitive(self) -> None:
        c = cfg({**AGENT, "app_owner": "Alice", "scopes": ["alice/Widgets"]})
        self.assertEqual(c.agents[0].scopes[0], Scope("alice", "Widgets"))

    def test_missing_and_malformed_config_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = config.default_paths({"HOME": tmp})
            with self.assertRaises(ConfigError) as ctx:
                config.load_config(paths)
            self.assertIn("identity import", str(ctx.exception))
            paths.config_dir.mkdir(parents=True)
            paths.config_file.write_text("version = [")
            with self.assertRaises(ConfigError):
                config.load_config(paths)

    def test_save_round_trips_and_writes_privately(self) -> None:
        original = parse_config({
            "version": 1,
            "human": {"github_login": "alice", "name": 'Al\u00efce "Q" Example', "email": "a@example.com",
                      "signing_key": "/k/id.pub"},
            "agent": [AGENT, {**AGENT, "name": "ci", "app_slug": "alice-ci", "scopes": ["alice/widgets", "alice/*"]}],
        })
        with tempfile.TemporaryDirectory() as tmp:
            paths = config.default_paths({"HOME": tmp})
            config.save_config(original, paths)
            self.assertEqual(config.load_config(paths), original)
            self.assertEqual(stat.S_IMODE(paths.config_file.stat().st_mode), 0o600)
            self.assertEqual([p.name for p in paths.config_dir.iterdir()], ["config.toml"])  # no temp files

    def test_xdg_overrides(self) -> None:
        p = config.default_paths({"HOME": "/h", "XDG_CONFIG_HOME": "/c", "XDG_CACHE_HOME": "/k"})
        self.assertEqual(p.config_file, Path("/c/countersign/config.toml"))
        self.assertEqual(p.token_cache_dir, Path("/k/countersign/tokens"))
        self.assertEqual(p.private_key("personal"), Path("/c/countersign/credentials/personal/private-key.pem"))


class ResolverTests(unittest.TestCase):
    def test_most_specific_scope_wins(self) -> None:
        c = cfg(
            {**AGENT, "name": "broad", "scopes": ["alice/*"]},
            {**AGENT, "name": "narrow", "app_slug": "alice-ci", "scopes": ["alice/widgets"]},
        )
        self.assertEqual(identity.resolve(c, Target("alice", "widgets")).name, "narrow")
        self.assertEqual(identity.resolve(c, Target("ALICE", "Widgets")).name, "narrow")
        self.assertEqual(identity.resolve(c, Target("alice", "gadgets")).name, "broad")

    def test_zero_or_several_matches_never_fall_back(self) -> None:
        c = cfg({**AGENT, "name": "a"}, {**AGENT, "name": "b", "app_slug": "other"})
        with self.assertRaises(ResolveError) as ctx:
            identity.resolve(c, Target("alice", "widgets"))
        self.assertIn("ambiguous", str(ctx.exception))
        with self.assertRaises(ResolveError) as ctx:
            identity.resolve(c, Target("acme", "widgets"))
        self.assertIn("scope add", str(ctx.exception))
        with self.assertRaises(ResolveError):
            identity.resolve(cfg(), Target("alice", "widgets"))

    def test_remote_urls_and_repo_arguments(self) -> None:
        for url in ("https://github.com/alice/widgets.git", "git@github.com:alice/widgets.git",
                    "ssh://git@github.com/alice/widgets", "https://github.com/alice/widgets/"):
            self.assertEqual(identity.parse_remote_url(url), Target("alice", "widgets"), url)
        for bad in ("https://gitlab.com/alice/widgets.git", "git@github.com:alice"):
            with self.assertRaises(TargetError):
                identity.parse_remote_url(bad)
        self.assertEqual(identity.parse_repo_arg("Acme/w.x_y-z"), Target("Acme", "w.x_y-z"))
        for bad in ("acme", "acme/w/x", "ac_me/w", "acme/w x"):
            with self.assertRaises(TargetError):
                identity.parse_repo_arg(bad)

    def test_target_follows_the_effective_push_remote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def git(*a: str) -> None:
                subprocess.run(["git", *a], cwd=tmp, check=True, capture_output=True)

            git("init", "-q", "-b", "feat")
            git("remote", "add", "origin", "git@github.com:upstream/widgets.git")
            git("remote", "add", "fork", "git@github.com:alice/widgets.git")
            git("remote", "add", "other", "git@github.com:bob/widgets.git")
            self.assertEqual(identity.current_target(cwd=tmp), Target("upstream", "widgets"))
            git("config", "remote.pushDefault", "fork")  # what `gh repo fork` sets up
            self.assertEqual(identity.current_target(cwd=tmp), Target("alice", "widgets"))
            git("config", "branch.feat.pushRemote", "other")
            self.assertEqual(identity.current_target(cwd=tmp), Target("bob", "widgets"))
            self.assertEqual(identity.current_target(remote="origin", cwd=tmp), Target("upstream", "widgets"))
            self.assertEqual(identity.current_target(repo="acme/x", cwd=tmp), Target("acme", "x"))
            with self.assertRaises(TargetError):
                identity.current_target(remote="missing", cwd=tmp)

    def test_cache_key_splits_on_the_first_double_underscore(self) -> None:
        self.assertEqual(Target("Alice", "My__Repo").cache_key, "alice__my__repo")


class FakeResponse(io.BytesIO):
    def __init__(self, status: int, body: object, headers: dict | None = None) -> None:
        super().__init__(json.dumps(body).encode())
        self.status = status
        self.headers = headers or {}


class FakeGitHub:
    """Routes `METHOD path` to canned responses and records requests (with their auth headers)."""

    def __init__(self, routes: dict[str, tuple[int, object] | tuple[int, object, dict]]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, str, str, object]] = []

    def __call__(self, req):
        path = req.full_url.removeprefix("https://api.test")
        body = json.loads(req.data) if req.data else None
        self.calls.append((req.get_method(), path, req.headers["Authorization"], body))
        status, payload, *rest = self.routes.get(f"{req.get_method()} {path}", (404, {"message": "Not Found"}))
        headers = rest[0] if rest else {}
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "err", headers, FakeResponse(status, payload))
        return FakeResponse(status, payload, headers)


def _b64d(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


@unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
class TokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.keydir = Path(tempfile.mkdtemp())
        cls.key = cls.keydir / "key.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(cls.key), "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "rsa", "-in", str(cls.key), "-pubout", "-out", str(cls.keydir / "pub.pem")],
                       check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.keydir, ignore_errors=True)

    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.paths = config.default_paths({"HOME": str(self.home)})
        self.agent = cfg(AGENT).agents[0]
        key = self.paths.private_key("personal")
        key.parent.mkdir(parents=True)
        shutil.copy(self.key, key)
        self.target = Target("alice", "widgets")

    def api(self, **overrides) -> tuple[github.GitHubApi, FakeGitHub]:
        expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
        routes = {
            "GET /repos/alice/widgets/installation": (200, {"id": 42}),
            "POST /app/installations/42/access_tokens": (201, {"token": "ghs_one", "expires_at": expires}),
            **overrides,
        }
        fake = FakeGitHub(routes)
        return github.GitHubApi("https://api.test", opener=fake), fake

    def test_jwt_is_rs256_signed_by_the_app_key_with_short_lifetime(self) -> None:
        now = 1_800_000_000
        jwt = github.app_jwt(self.agent, self.paths.private_key("personal"), now=now)
        header, payload, sig = jwt.split(".")
        self.assertEqual(json.loads(_b64d(header)), {"alg": "RS256", "typ": "JWT"})
        claims = json.loads(_b64d(payload))
        self.assertEqual(claims, {"iat": now - 60, "exp": now + 540, "iss": "1000003"})
        sigfile = self.home / "sig"
        sigfile.write_bytes(_b64d(sig))
        res = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(self.keydir / "pub.pem"), "-signature", str(sigfile)],
            input=f"{header}.{payload}".encode(), capture_output=True, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_missing_key_is_a_clear_error(self) -> None:
        self.paths.private_key("personal").unlink()
        with self.assertRaises(github.GitHubError) as ctx:
            github.app_jwt(self.agent, self.paths.private_key("personal"))
        self.assertIn("identity add agent", str(ctx.exception))

    def test_token_is_limited_to_the_one_repository(self) -> None:
        api, fake = self.api()
        token = github.mint_token(self.paths, self.agent, self.target, api)
        self.assertEqual(token.value, "ghs_one")
        method, path, auth, body = fake.calls[1]
        self.assertEqual((method, path, body), ("POST", "/app/installations/42/access_tokens", {"repositories": ["widgets"]}))
        self.assertTrue(auth.startswith("Bearer ey"))  # the App JWT, not a token

    def test_not_installed_auth_failure_and_rate_limit(self) -> None:
        api, _ = self.api(**{"GET /repos/alice/widgets/installation": (404, {"message": "Not Found"})})
        with self.assertRaises(github.NotInstalled) as ctx:
            github.mint_token(self.paths, self.agent, self.target, api)
        self.assertIn("identity grant personal alice/widgets", str(ctx.exception))

        api, _ = self.api(**{"GET /repos/alice/widgets/installation": (401, {"message": "Bad credentials"})})
        with self.assertRaises(github.GitHubError) as ctx:
            github.mint_token(self.paths, self.agent, self.target, api)
        self.assertIn("clock", str(ctx.exception))

        api, _ = self.api(**{"GET /repos/alice/widgets/installation": (
            403, {"message": "rate limited"}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000000"})})
        with self.assertRaises(github.GitHubError) as ctx:
            github.mint_token(self.paths, self.agent, self.target, api)
        self.assertIn("rate limit", str(ctx.exception))

    def test_cache_is_private_atomic_reused_and_refreshed_before_expiry(self) -> None:
        api, fake = self.api()
        first = github.get_token(self.paths, self.agent, self.target, api)
        second = github.get_token(self.paths, self.agent, self.target, api)
        self.assertEqual(first, second)
        self.assertEqual(len(fake.calls), 2)  # minted once
        cache = self.paths.token_cache_dir / "personal" / "alice__widgets"
        self.assertEqual(stat.S_IMODE(cache.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(cache.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.paths.token_cache_dir.stat().st_mode), 0o700)
        self.assertEqual([p.name for p in cache.parent.iterdir()], ["alice__widgets"])  # no temp files left

        # Within 5 minutes of expiry the token is replaced.
        cache.write_text(f"{int(time.time()) + 200} ghs_old\n")
        self.assertEqual(github.get_token(self.paths, self.agent, self.target, api).value, "ghs_one")
        self.assertEqual(len(fake.calls), 4)

        for junk in ("", "garbage", "notanumber ghs_x", "123"):
            cache.write_text(junk)
            self.assertIsNone(github.read_cached(self.paths, self.agent, self.target))

    def test_list_installations(self) -> None:
        api, _ = self.api(**{
            "GET /app/installations?per_page=100": (200, [
                {"id": 1, "account": {"login": "alice"}, "repository_selection": "selected"},
                {"id": 2, "account": {"login": "acme"}, "repository_selection": "all"},
            ]),
            "POST /app/installations/1/access_tokens": (201, {"token": "ghs_list", "expires_at": "2099-01-01T00:00:00Z"}),
            "GET /installation/repositories?per_page=100&page=1": (200, {"repositories": [
                {"full_name": "alice/widgets"}, {"full_name": "alice/notes"}]}),
        })
        with mock.patch.object(github, "app_jwt", return_value="jwt"):
            insts = github.list_installations(self.paths, self.agent, api)
        self.assertEqual(insts[0], github.Installation("alice", "selected", ("alice/notes", "alice/widgets"), 1))
        self.assertEqual(insts[1].repository_selection, "all")
        notes = cli._mismatches(cfg({**AGENT, "scopes": ["alice/widgets", "alice/gadgets"]}).agents[0], insts)
        self.assertIn("scope alice/gadgets: the App is not installed on this repository", notes)
        self.assertIn("installed on alice/notes, which no scope covers", notes)
        self.assertIn("installed on acme, which no scope covers (public App?)", notes)


class CliTests(unittest.TestCase):
    """`token` and `exec` end to end, with GitHub faked at the GitHubApi boundary."""

    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        patcher = mock.patch.dict(os.environ, {**env, "HOME": str(self.home)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        paths = config.default_paths()
        paths.config_dir.mkdir(parents=True)
        paths.config_file.write_text(
            'version = 1\n[[agent]]\nname = "personal"\napp_owner = "alice"\napp_id = 7\n'
            'app_slug = "alice-agent"\nbot_user_id = 8\nscopes = ["alice/*"]\n'
        )
        self.token = github.Token("ghs_cli", int(time.time()) + 3600)

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_token_prints_only_the_token_on_success(self) -> None:
        with mock.patch.object(github, "get_token", return_value=self.token) as get:
            code, out, _ = self.run_cli("token", "--repo", "alice/widgets")
        self.assertEqual((code, out), (0, "ghs_cli\n"))
        self.assertEqual(get.call_args.args[2], Target("alice", "widgets"))

    def test_token_failures_print_the_placeholder_with_the_right_exit_code(self) -> None:
        for argv, side_effect, expected in (
            (("token", "--repo", "acme/widgets"), None, 3),  # no identity in scope
            (("token", "--repo", "not-a-repo"), None, 2),
            (("token", "--repo", "alice/widgets"), github.NotInstalled("not installed"), 3),
            (("token", "--repo", "alice/widgets"), github.GitHubError("boom"), 1),
        ):
            with mock.patch.object(github, "get_token", side_effect=side_effect or AssertionError("unreachable")):
                code, out, err = self.run_cli(*argv)
            self.assertEqual(code, expected, argv)
            self.assertEqual(out, "countersign-token-failed\n", argv)
            self.assertTrue(err.startswith("countersign: "), err)

    def test_exec_runs_with_the_agent_token(self) -> None:
        with mock.patch.object(github, "get_token", return_value=self.token), \
                mock.patch.object(cli.os, "execvpe") as execvpe:
            self.run_cli("exec", "--repo", "alice/widgets", "--", "gh", "pr", "list")
        file, cmd, env = execvpe.call_args.args
        self.assertEqual((file, cmd), ("gh", ["gh", "pr", "list"]))
        self.assertEqual((env["GH_TOKEN"], env["GITHUB_TOKEN"]), ("ghs_cli", "ghs_cli"))

    def test_exec_never_runs_the_command_without_a_token(self) -> None:
        with mock.patch.object(github, "get_token", side_effect=github.GitHubError("down")), \
                mock.patch.object(cli.os, "execvpe") as execvpe:
            code, _, err = self.run_cli("exec", "--repo", "alice/widgets", "--", "gh", "pr", "list")
        self.assertEqual(code, 1)
        execvpe.assert_not_called()
        self.assertIn("not running 'gh'", err)
        code, _, _ = self.run_cli("exec", "--repo", "alice/widgets")
        self.assertEqual(code, 2)

    def test_identity_list_offline_and_json(self) -> None:
        code, out, _ = self.run_cli("identity", "list", "--offline")
        self.assertEqual(code, 0)
        self.assertIn("alice-agent[bot] <8+alice-agent[bot]@users.noreply.github.com>", out)
        code, out, _ = self.run_cli("identity", "list", "--offline", "--json")
        data = json.loads(out)
        self.assertEqual(data["agents"][0]["scopes"], ["alice/*"])
        self.assertIsNone(data["agents"][0]["installations"])

    def test_identity_list_reports_lookup_errors_per_agent(self) -> None:
        with mock.patch.object(github, "list_installations", side_effect=github.GitHubError("no key")):
            code, out, _ = self.run_cli("identity", "list")
        self.assertEqual(code, 0)
        self.assertIn("installed   unknown: no key", out)


if __name__ == "__main__":
    unittest.main()
