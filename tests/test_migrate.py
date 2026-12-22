"""`countersign identity import` and `countersign doctor` (design 0002): a fake legacy setup in a
scratch HOME (git settings in an included file, App directories with real RSA keys) and a fake
GitHub."""

from __future__ import annotations

import functools
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from countersign import config, doctor, github, migrate, presence
from countersign.migrate import ImportError_

LEGACY = {
    "alice": ("alice-agent", 1000004, 1000003),
    "Acme-Labs": ("acme-alice-agent", 1000005, 1000006),
}


class FakeApi:
    def __init__(self, routes: dict) -> None:
        self.routes = routes

    def request(self, method, path, auth, body=None):
        status, data = self.routes.get(f"{method} {path}", (404, {"message": "Not Found"}))
        return github.Response(status, data, {})


@unittest.skipUnless(shutil.which("openssl") and shutil.which("git"), "needs openssl and git")
class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        for k in [k for k in os.environ if k.startswith("XDG_")]:
            os.environ.pop(k)
        self.paths = config.default_paths()
        self.run = functools.partial(subprocess.run, env=dict(os.environ))
        local = self.home / ".gitconfig.local"
        (self.home / ".gitconfig").write_text("[include]\n\tpath = ~/.gitconfig.local\n")
        lines = []
        for owner, (slug, bot_id, app_id) in LEGACY.items():
            appdir = self.home / ".config" / f"{slug}-legacy"
            appdir.mkdir(parents=True)
            (appdir / "app-id").write_text(f"{app_id}\n")
            subprocess.run(["openssl", "genrsa", "-out", str(appdir / "private-key.pem"), "2048"],
                           check=True, capture_output=True)
            lines += [f'[agent "{owner.lower()}"]', f"\tname = {slug}[bot]",
                      f"\temail = {bot_id}+{slug}[bot]@users.noreply.github.com", f"\tappdir = ~/.config/{slug}-legacy"]
        local.write_text("\n".join(lines) + "\n")
        self.paths.config_dir.mkdir(parents=True)
        self.paths.config_file.write_text("version = 1\n")
        self.bin = self.home / ".local" / "bin"
        self.bin.mkdir(parents=True)
        (self.bin / "gh-app-token").write_text("#!/bin/sh\necho legacy\n")
        self.api = FakeApi({
            "GET /app": (200, {"id": 1000003, "slug": "alice-agent"}),
        })

    def appdir(self, owner: str) -> Path:
        return self.home / ".config" / f"{LEGACY[owner][0]}-legacy"


class ImportTests(Base):
    def apps(self) -> FakeApi:
        """GET /app answers per App, keyed by the JWT's issuer."""
        api = self.api

        def request(method, path, auth, body=None):
            if path == "/app":
                import base64
                import json
                claims = json.loads(base64.urlsafe_b64decode(auth.split(".")[1] + "=="))
                for slug, _, app_id in LEGACY.values():
                    if claims["iss"] == str(app_id):
                        return github.Response(200, {"id": app_id, "slug": slug}, {})
            return FakeApi.request(api, method, path, auth, body)

        api.request = request  # type: ignore[method-assign]
        return api

    def test_reads_legacy_settings_through_includes(self) -> None:
        found = migrate.legacy_agents(self.run)
        self.assertEqual([(a.owner, a.slug) for a in found], [("acme-labs", "acme-alice-agent"), ("alice", "alice-agent")])

    def test_imports_keys_config_and_shim(self) -> None:
        result = migrate.import_agents(self.paths, api=self.apps(), bin_dir=self.bin, run=self.run, say=lambda s: None)
        self.assertEqual(len(result.imported), 2)
        cfg = config.load_config(self.paths)
        alice = cfg.agent("alice")
        self.assertEqual((alice.app_id, alice.app_slug, alice.bot_user_id), (1000003, "alice-agent", 1000004))
        self.assertEqual(alice.git_email, "1000004+alice-agent[bot]@users.noreply.github.com")
        self.assertEqual([str(s) for s in cfg.agent("acme-labs").scopes], ["acme-labs/*"])
        for name, owner in (("alice", "alice"), ("acme-labs", "Acme-Labs")):
            key = self.paths.private_key(name)
            self.assertIn("PRIVATE KEY", key.read_text())
            self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
            self.assertFalse((self.appdir(owner) / "private-key.pem").exists(), "the key is moved, not copied")
        self.assertEqual((self.bin / "gh-app-token").read_text(), migrate.SHIM)
        self.assertEqual((self.bin / "gh-app-token.legacy").read_text(), "#!/bin/sh\necho legacy\n")

        again = migrate.import_agents(self.paths, api=self.apps(), bin_dir=self.bin, run=self.run, say=lambda s: None)
        self.assertEqual(again.imported, ())
        self.assertEqual(len(again.skipped), 2)

    def test_a_key_for_another_app_is_not_imported(self) -> None:
        with self.assertRaises(ImportError_):
            migrate.import_agents(self.paths, api=FakeApi({"GET /app": (200, {"id": 1, "slug": "x"})}),
                                  bin_dir=self.bin, run=self.run, say=lambda s: None)
        self.assertTrue((self.appdir("Acme-Labs") / "private-key.pem").exists())
        self.assertEqual(config.load_config(self.paths).agents, ())
        self.assertEqual((self.bin / "gh-app-token").read_text(), "#!/bin/sh\necho legacy\n")

    def test_inconsistent_legacy_settings_are_reported(self) -> None:
        legacy = migrate.LegacyAgent("alice", "alice-agent[bot]", "9+other[bot]@users.noreply.github.com",
                                     self.appdir("alice"))
        with self.assertRaises(ImportError_):
            migrate.plan(legacy, config.Config())
        (self.appdir("alice") / "app-id").write_text("not a number")
        legacy = migrate.LegacyAgent("alice", "alice-agent[bot]", "1000004+alice-agent[bot]@users.noreply.github.com",
                                     self.appdir("alice"))
        with self.assertRaises(ImportError_):
            migrate.plan(legacy, config.Config())

    def test_shim_forwards_to_countersign_token(self) -> None:
        migrate.install_shim(self.bin)
        fake = self.home / "fakebin"
        fake.mkdir()
        (fake / "countersign").write_text('#!/bin/sh\necho "countersign $*"\n')
        (fake / "countersign").chmod(0o755)
        env = {"PATH": f"{fake}:/usr/bin:/bin"}
        out = subprocess.run([str(self.bin / "gh-app-token"), "acme/widgets"], env=env, capture_output=True, text=True,
                             check=True).stdout
        self.assertEqual(out, "countersign token --repo acme/widgets\n")
        out = subprocess.run([str(self.bin / "gh-app-token")], env=env, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, "countersign token\n")


class ImportCommandTests(Base):
    """Which human step `identity import` runs first."""

    def run_import(self) -> tuple[mock.Mock, mock.Mock, int]:
        import io
        from contextlib import redirect_stderr, redirect_stdout

        from countersign import cli, human

        result = migrate.ImportResult((), (), None)
        with mock.patch.object(human, "add_human") as add, \
                mock.patch.object(cli, "require_human", return_value=(object(), 0)) as req, \
                mock.patch.object(migrate, "import_agents", return_value=result), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = cli.main(["identity", "import"])
        return add, req, code

    def test_without_a_human_identity_it_runs_identity_add_human(self) -> None:
        # Covers both no anchor (bootstrap) and an anchor created by another tool (presence).
        for setup in (lambda: self.paths.config_file.unlink(),  # no config
                      lambda: self.paths.config_file.write_text("version = 1\n")):  # config without [human]
            setup()
            add, req, code = self.run_import()
            self.assertEqual(code, 0)
            add.assert_called_once()
            req.assert_not_called()

    def test_with_a_human_identity_it_asks_for_presence(self) -> None:
        config.save_config(config.Config(human=config.Human("alice", "A", "a@e", "/k.pub")), self.paths)
        add, req, code = self.run_import()
        self.assertEqual(code, 0)
        req.assert_called_once()
        add.assert_not_called()

    def test_a_broken_config_stops_the_import(self) -> None:
        self.paths.config_file.write_text("version = [")
        add, req, code = self.run_import()
        self.assertEqual(code, 1)
        add.assert_not_called()


class DoctorTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.agent = config.Agent("alice", "alice", 1000003, "alice-agent", 1000004, (config.Scope("alice", None),))
        config.save_config(config.Config(agents=(self.agent,)), self.paths)
        config.write_private(self.paths.private_key("alice"), (self.appdir("alice") / "private-key.pem").read_bytes())
        self.good = FakeApi({
            "GET /app": (200, {"id": 1000003, "slug": "alice-agent"}),
            "GET /users/alice-agent%5Bbot%5D": (200, {"id": 1000004}),
        })

    def statuses(self, checks: list[doctor.Check]) -> dict[str, str]:
        return {c.name: c.status for c in checks}

    def test_a_healthy_agent(self) -> None:
        with mock.patch.object(github, "list_installations",
                               return_value=[github.Installation("alice", "all", ())]):
            checks = doctor.agent_checks(self.paths, self.agent, self.good)
        self.assertTrue(all(c.status == doctor.OK for c in checks), checks)

    def test_agent_problems_name_their_fix(self) -> None:
        os.chmod(self.paths.private_key("alice"), 0o644)
        wrong = FakeApi({"GET /app": (200, {"id": 9, "slug": "other"}),
                         "GET /users/alice-agent%5Bbot%5D": (200, {"id": 5})})
        with mock.patch.object(github, "list_installations", return_value=[]):
            checks = doctor.agent_checks(self.paths, self.agent, wrong)
        by_name = {c.name: c for c in checks}
        self.assertEqual(by_name["agent alice key files"].status, doctor.FAIL)
        self.assertIn("chmod", by_name["agent alice key files"].fix)
        self.assertEqual(by_name["agent alice App"].status, doctor.FAIL)
        self.assertEqual(by_name["agent alice bot user"].status, doctor.FAIL)
        self.assertEqual(by_name["agent alice installations"].status, doctor.WARN)
        self.paths.private_key("alice").unlink()
        self.assertIn("rotate-key", doctor.agent_checks(self.paths, self.agent, wrong)[0].fix)

    def test_human_checks(self) -> None:
        keys = self.home / "keys"
        keys.mkdir()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "pw", "-f", str(keys / "h")], check=True)
        material = " ".join((keys / "h.pub").read_text().split()[:2])
        cfg = config.Config(human=config.Human("alice", "A", "a@e", str(keys / "h.pub")))
        anchor = presence.trust_anchor(self.paths)
        config.write_private(anchor, f"a@e {material}\n".encode())
        api = FakeApi({"GET /users/alice/ssh_signing_keys": (200, [{"key": material}])})
        checks = doctor.human_checks(self.paths, cfg, api, lambda k: "true")
        self.assertTrue(all(c.status == doctor.OK for c in checks), checks)
        api = FakeApi({"GET /users/alice/ssh_signing_keys": (200, [])})
        config.write_private(anchor, b"a@e ssh-ed25519 AAAAother\n")
        st = self.statuses(doctor.human_checks(self.paths, cfg, api, lambda k: ""))
        self.assertEqual((st["trust anchor"], st["GitHub signing key"], st["commit.gpgsign"]),
                         (doctor.FAIL, doctor.FAIL, doctor.FAIL))

    def test_missing_config_points_to_import(self) -> None:
        self.paths.config_file.unlink()
        checks = doctor.run_doctor(self.paths, api=self.good, git_config=lambda k: "")
        self.assertEqual(checks[-1].status, doctor.FAIL)
        self.assertIn("identity import", checks[-1].fix)


if __name__ == "__main__":
    unittest.main()
