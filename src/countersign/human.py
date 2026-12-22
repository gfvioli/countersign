"""`countersign identity add human`: the human's signing identity and the presence trust anchor
(design 0002 "Human identity", design 0005 "First-run bootstrap"). Replaces `git setup-signing`.

The command is human-only and runs the human's own `gh` login for GitHub calls. It:
1. requires the controlling terminal;
2. finds (or creates, with `ssh-keygen -a 100`) a passphrase-protected SSH signing key;
3. proves the human holds it: on first run, a live test signature at the terminal before any trust
   anchor exists; afterwards, a presence proof against the *existing* anchor (with `--rotate`,
   proved by the old key, then a test signature by the new one);
4. registers the key on GitHub as a signing key, and checks it is listed for the account;
5. writes the trust anchor (`credentials/human/allowed_signers`), `[human]` in config.toml, and
   `git/human.gitconfig` (+ a git `allowed_signers`), included once from the global git config.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from countersign import config as cs_config
from countersign import presence

DEFAULT_KEY = "~/.ssh/id_ed25519_signing"


class HumanSetupError(Exception):
    """Setup could not complete (exit code 1)."""


@dataclass(frozen=True)
class GitHubUser:
    login: str
    id: int
    name: str

    @property
    def noreply(self) -> str:
        return f"{self.id}+{self.login}@users.noreply.github.com"


class GhCli:
    """GitHub calls with the human's own `gh` login (human-only command, never run by agents)."""

    def _gh(self, *args: str) -> str:
        exe = shutil.which("gh")
        if not exe:
            raise HumanSetupError("the GitHub CLI (gh) is required: https://cli.github.com")
        res = subprocess.run([exe, *args], capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise HumanSetupError(f"gh {' '.join(args[:2])} failed: {res.stderr.strip() or res.returncode}")
        return res.stdout

    def user(self) -> GitHubUser:
        data = json.loads(self._gh("api", "user"))
        return GitHubUser(str(data["login"]), int(data["id"]), str(data.get("name") or data["login"]))

    def signing_keys(self, login: str) -> list[str]:
        data = json.loads(self._gh("api", f"users/{login}/ssh_signing_keys"))
        return [" ".join(str(k["key"]).split()[:2]) for k in data]

    def add_signing_key(self, pub: Path, title: str) -> None:
        try:
            self._gh("ssh-key", "add", str(pub), "--type", "signing", "--title", title)
        except HumanSetupError as exc:
            raise HumanSetupError(
                f"{exc}\nIf the gh login lacks the scope, run: gh auth refresh -h github.com -s admin:ssh_signing_key"
            ) from None


def _key_material(pub: Path) -> str:
    """`<type> <base64>` of a public key file (without the comment)."""
    try:
        return " ".join(pub.read_text().split()[:2])
    except OSError as exc:
        raise HumanSetupError(f"cannot read {pub}: {exc.strerror}") from None


def _git_global(*args: str) -> str:
    res = subprocess.run(["git", "config", "--global", *args], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def find_key(explicit: str | None, cfg: cs_config.Config | None) -> Path | None:
    """The private signing key to use: --key, the configured one, git's user.signingkey, or the
    conventional default. None when none exists yet."""
    candidates = [explicit] if explicit else [
        cfg.human.signing_key if cfg and cfg.human else None,
        _git_global("user.signingkey") or None,
        DEFAULT_KEY,
    ]
    for c in candidates:
        if not c:
            continue
        key = presence.private_key_path(c)
        if key.is_file() and Path(str(key) + ".pub").is_file():
            return key
        if explicit:
            raise HumanSetupError(f"{key} (and {key}.pub) not found")
    return None


def generate_key(name: str) -> Path:
    key = presence.private_key_path(DEFAULT_KEY)
    key.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    print(f"Creating your signing key at {key}. Choose a strong passphrase; it is what proves you are you.")
    res = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-a", "100", "-C", f"{name} (human signing key)", "-f", str(key)],
        env=presence._isolated_env(), check=False,
    )
    if res.returncode != 0:
        raise HumanSetupError("ssh-keygen could not create the key")
    return key


def test_signature(key: Path, principal: str) -> None:
    """A live signature at the terminal with `key`, verified against a throwaway anchor holding only
    its public key: proves the human can unlock it before it becomes trusted."""
    import tempfile

    payload = presence.make_challenge("identity add human: test signature", None, None)
    print(f"Test signature with {key}:")
    sig = presence.sign(payload, key)
    with tempfile.TemporaryDirectory() as tmp:
        anchor = Path(tmp, "allowed_signers")
        anchor.write_text(f"{principal} {_key_material(Path(str(key) + '.pub'))}\n")
        presence.verify(payload, sig, anchor, principal)
    presence.check_fresh(payload)


_KEY_TYPE = re.compile(r"^(?:ssh-|ecdsa-|sk-ssh-|sk-ecdsa-)[a-z0-9@.-]+$")


def _anchor_key(anchor: Path) -> str | None:
    """`<type> <base64>` of the first signer in an `allowed_signers` file. Lines are
    `principals [options] keytype base64 [comment]`; options such as `namespaces="..."` sit
    between the principals and the key, so the key is found by its type, not its position."""
    try:
        lines = anchor.read_text().splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split()
        for i, token in enumerate(parts[1:-1], start=1):
            if _KEY_TYPE.match(token):
                return f"{token} {parts[i + 1]}"
    return None


def write_git_settings(paths: cs_config.Paths, pub: Path, principals: list[str]) -> Path:
    """`git/human.gitconfig` + `git/allowed_signers`, and one include line in the global config."""
    git_dir = paths.config_dir / "git"
    signers = git_dir / "allowed_signers"
    material = _key_material(pub)
    cs_config.write_private(signers, "".join(f"{p} {material}\n" for p in principals).encode(), 0o644)
    gitconfig = git_dir / "human.gitconfig"
    body = (
        "# Human-only SSH commit and tag signing, written by `countersign identity add human`.\n"
        "# Agents commit through `git agent`, which disables signing.\n"
        f"[gpg]\n\tformat = ssh\n[gpg \"ssh\"]\n\tallowedSignersFile = {signers}\n"
        f"[user]\n\tsigningkey = {pub}\n[commit]\n\tgpgsign = true\n[tag]\n\tgpgsign = true\n"
    )
    cs_config.write_private(gitconfig, body.encode(), 0o644)
    includes = _git_global("--get-all", "include.path").splitlines()
    wanted = {str(gitconfig), str(gitconfig).replace(str(Path.home()), "~", 1)}
    if not wanted & set(includes):
        subprocess.run(["git", "config", "--global", "--add", "include.path", str(gitconfig)], check=True)
    return gitconfig


@dataclass(frozen=True)
class Result:
    login: str
    email: str
    key: Path
    registered_now: bool
    rotated: bool
    bootstrapped: bool


def add_human(
    paths: cs_config.Paths,
    key_arg: str | None = None,
    rotate: bool = False,
    gh: GhCli | None = None,
    tty_path: str = presence.TTY,
) -> Result:
    gh = gh or GhCli()
    os.close(presence.open_terminal(tty_path))  # refuse early without a terminal

    try:
        cfg = cs_config.load_config(paths)
    except cs_config.ConfigError:
        if paths.config_file.exists():
            raise  # a broken config is fixed by hand, never overwritten
        cfg = cs_config.Config()

    user = gh.user()
    key = find_key(key_arg, cfg) or generate_key(user.name)
    pub = Path(str(key) + ".pub")
    presence.refuse_empty_passphrase(key)
    material = _key_material(pub)

    anchor = presence.trust_anchor(paths)
    anchored = _anchor_key(anchor)
    bootstrapped = anchored is None
    if anchored is not None:
        if anchored != material and not rotate:
            raise presence.PresenceError(
                f"the trust anchor holds a different key than {pub}; pass --rotate to replace it "
                "(proved with the current key first)"
            )
        # Prove presence against the existing anchor. Without a [human] entry (e.g. another tool
        # created the anchor), the key being added must be the anchored one: it proves itself.
        if cfg.human is not None:
            prove_with = cfg.human.signing_key
        elif anchored == material:
            prove_with = str(pub)
        else:
            raise HumanSetupError(
                "the trust anchor holds another key and config.toml names no current key to prove "
                "the rotation with; run `countersign identity add human --key <the anchored key>` first"
            )
        presence.require_presence(
            paths, prove_with, "identity add human" + (" --rotate" if rotate else ""),
            {"key": material}, None, f"{'rotate to' if anchored != material else 'refresh'} {pub}",
        )
    if bootstrapped or anchored != material:
        test_signature(key, user.noreply)

    registered_now = False
    if material not in gh.signing_keys(user.login):
        gh.add_signing_key(pub, f"countersign-{socket.gethostname()}")
        registered_now = True
        if material not in gh.signing_keys(user.login):
            raise HumanSetupError(f"GitHub does not list {pub} as a signing key of {user.login} yet")

    if bootstrapped or anchored != material:
        # Written only when created or rotated: other tools verify against the same file.
        cs_config.write_private(anchor, f"{user.noreply} {material}\n".encode())
    human = cs_config.Human(user.login, user.name, user.noreply, str(pub))
    cs_config.save_config(replace(cfg, human=human), paths)
    principals = list(dict.fromkeys([user.noreply, _git_global("user.email") or user.noreply]))
    write_git_settings(paths, pub, principals)
    presence.append_audit(paths, {"event": "identity add human", "login": user.login,
                                  "fingerprint": presence.fingerprint(key), "rotated": anchored not in (None, material),
                                  "bootstrapped": bootstrapped})
    return Result(user.login, user.noreply, key, registered_now, anchored not in (None, material), bootstrapped)
