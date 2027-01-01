"""The `countersign` command line (design 0006).

Subcommands land with their waves (identity: wave 2, adopt/update: wave 3, protect/override:
wave 4, init TUI: wave 5). Exit codes: 0 success, 1 operational error, 2 usage error,
3 policy refusal.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from countersign import __version__

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_POLICY = 0, 1, 2, 3

COMPANION_COMMANDS = (
    "git agent <commit|rebase|cherry-pick|revert|merge|pull|am> ...  commit as the agent's bot",
    "git agent-push [--force-with-lease] [--base <branch>]          push as GitHub-Verified bot commits",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="countersign",
        description="Verified, human-countersigned AI agent workflows for GitHub repositories.",
        epilog="Also:\n  countersign guard <check-tool|claude-hook|antigravity-hook|rules|paths>"
        "   the L1 rule engine (harness hooks)\n\nCompanion commands installed alongside countersign:\n  "
        + "\n  ".join(COMPANION_COMMANDS),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"countersign {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    identity = sub.add_parser("identity", help="agent and human identities")
    isub = identity.add_subparsers(dest="identity_command", metavar="<subcommand>")
    add = isub.add_parser("add", help="add an identity (human-only)")
    asub = add.add_subparsers(dest="kind", metavar="<human|agent>")
    add_human = asub.add_parser(
        "human",
        help="your signing key, GitHub registration and the presence trust anchor",
        description="Finds or creates your passphrase-protected SSH signing key, registers it on GitHub "
        "with your gh login, and writes the presence trust anchor, [human] in config.toml and git's "
        "signing settings. Human-only: needs your terminal and passphrase.",
    )
    add_human.add_argument("--key", metavar="PATH", help="private key to use (default: the configured key, "
                           "git's user.signingkey, or ~/.ssh/id_ed25519_signing; created if none exists)")
    add_human.add_argument("--rotate", action="store_true",
                           help="replace the trusted key (proved with the current key first)")
    add_agent = asub.add_parser(
        "agent",
        help="create a GitHub App for your agents (manifest flow)",
        description="Creates a least-privilege GitHub App owned by --owner through GitHub's manifest flow "
        "(your browser opens; you click 'Create GitHub App'), stores its private key without printing it, "
        "and records the identity. Human-only.",
    )
    add_agent.add_argument("name", help="local handle, e.g. 'personal' or 'acme'")
    add_agent.add_argument("--owner", required=True, help="user or organization that owns the App")
    add_agent.add_argument("--app-name", help="the App's name on GitHub (default: <owner>-agent)")
    add_agent.add_argument("--scope", action="append", default=[], metavar="OWNER/*|OWNER/REPO",
                           help="where this machine uses the identity (default: <owner>/*); repeatable")

    scope = isub.add_parser("scope", help="change where an agent identity is used (human-only)")
    ssub = scope.add_subparsers(dest="scope_command", metavar="<add|remove>")
    for verb in ("add", "remove"):
        sp = ssub.add_parser(verb, help=f"{verb} scopes")
        sp.add_argument("agent")
        sp.add_argument("scopes", nargs="+", metavar="OWNER/*|OWNER/REPO")

    grant = isub.add_parser("grant", help="add a repository to the App's installation and scopes (human-only)")
    grant.add_argument("agent")
    grant.add_argument("repo", metavar="OWNER/REPO")

    rotate = isub.add_parser("rotate-key", help="replace an App's private key (human-only)")
    rotate.add_argument("agent")
    rotate.add_argument("--from", dest="new_key", metavar="PEM",
                        help="the key downloaded from the App's settings page (moved, never printed)")

    remove = isub.add_parser("remove", help="forget an agent identity and delete its key (human-only)")
    remove.add_argument("agent")

    isub.add_parser(
        "import",
        help="migrate the legacy agent.<owner>.* + gh-app-token setup (human-only)",
        description="Sets up your human identity first if needed (first-run bootstrap), then moves each "
        "legacy App key into countersign's credentials after checking it authenticates as that App, "
        "writes the agent identities, and replaces ~/.local/bin/gh-app-token with a shim. Human-only.",
    )
    ls = isub.add_parser("list", help="identities, scopes, App installations and mismatches")
    ls.add_argument("--json", action="store_true", help="machine-readable output")
    ls.add_argument("--offline", action="store_true", help="skip the GitHub lookups of installations")

    presence = sub.add_parser("presence", help="human presence proofs (human-only)")
    psub = presence.add_subparsers(dest="presence_command", metavar="<subcommand>")
    psub.add_parser(
        "check",
        help="self-test: sign a challenge with your signing key at this terminal",
        description="Proves you can complete a presence proof: your passphrase-protected signing key "
        "signs a challenge at this terminal, verified against the trust anchor. Human-only.",
    )

    ad = sub.add_parser(
        "adopt",
        help="write countersign's managed files, .countersign.toml and the lock into this repository",
        description="Plans every managed file, block and hook entry against the working tree. Files that "
        "exist and differ are conflicts: nothing is written until each is resolved with --adopt-existing "
        "(keep yours, recorded as ejected) or --overwrite.",
    )
    ad.add_argument("--name", help="project name (default: the directory name)")
    ad.add_argument("--maintainer", action="append", default=[], metavar="LOGIN",
                    help="human maintainer (default: your human identity); repeatable")
    ad.add_argument("--accepted-bot", action="append", default=[], metavar="SLUG[bot]",
                    help="agent bot accepted on PRs (default: this repository's agent identity); repeatable")
    ad.add_argument("--engine", choices=("vendored", "installed"), default="vendored",
                    help="which guard the harness adapters run (installed: countersign itself only)")
    ad.add_argument("--modules", help="comma-separated modules (default: all)")
    ad.add_argument("--adopt-existing", action="store_true", help="keep conflicting files and eject them")
    ad.add_argument("--overwrite", action="store_true", help="replace conflicting content with countersign's")
    ad.add_argument("--dry-run", action="store_true", help="show the plan, write nothing")

    up = sub.add_parser(
        "update",
        allow_abbrev=False,  # the guard matches the full names of human-only flags
        help="bring managed files to the installed countersign version (leaves changes uncommitted)",
        description="Replaces managed content that is unchanged since the lock, reports (and keeps) "
        "modified content, removes content no longer shipped, and writes the new lock and version. "
        "Needs a clean working tree. It commits only with --open-pr.",
    )
    up.add_argument("--force", action="store_true", help="also replace locally modified managed content")
    up.add_argument("--from-source", action="store_true",
                    help="render from this checkout's src/countersign (countersign's own repository; human-only)")
    up.add_argument("--branch", action="store_true",
                    help="work on a new branch, countersign/update-<version>, from the default branch")
    up.add_argument("--open-pr", action="store_true",
                    help="--branch, then commit, push and open the pull request as the agent")
    up.add_argument("--as-human", action="store_true",
                    help="with --open-pr: use your own signature and gh login instead (human-only)")
    st = sub.add_parser("status", help="installed vs pinned version, drift, pending changes, hooks")
    st.add_argument("--json", action="store_true", help="machine-readable output")
    ej = sub.add_parser("eject", help="make a managed path the project's own (human-only)")
    ej.add_argument("path", help="a managed path, e.g. scripts/install-hooks.sh")

    doc = sub.add_parser("doctor", help="check tools, identities, keys, App installations and this repository")
    doc.add_argument("--identity", metavar="AGENT", help="check only this agent identity")
    doc.add_argument("--json", action="store_true", help="machine-readable output")

    ov = sub.add_parser(
        "override",
        help="relax one guard rule for a while with a signed, expiring override (human-only)",
        description="countersign override <rule> --for 30m --reason TEXT [--repo OWNER/REPO | --all-repos]  "
        "(human-only: signs with your passphrase-protected key); countersign override list [--json]; "
        "countersign override revoke <id> (anyone). Credentials, guard self-protection and the human-only "
        "rule can never be overridden.",
    )
    ov.add_argument("rule", help="guard rule id (see `countersign guard rules`), or 'list' / 'revoke'")
    ov.add_argument("oid", nargs="?", metavar="ID", help="override id, for 'revoke'")
    ov.add_argument("--for", dest="duration", default="30m", help="how long (max 8h; default 30m)")
    ov.add_argument("--reason", default="", help="why (required; recorded in the override and audit log)")
    ov.add_argument("--repo", metavar="OWNER/REPO", help="repository (default: this repository's origin)")
    ov.add_argument("--all-repos", action="store_true", help="every repository (explicit)")
    ov.add_argument("--json", action="store_true", help="machine-readable list")

    tok = sub.add_parser(
        "token",
        help="print an installation token for the repository (agents: prefer `exec`)",
        description="Prints a token that only works on one repository. On failure it prints "
        "the invalid placeholder 'countersign-token-failed' and exits non-zero, so "
        "`GH_TOKEN=$(countersign token) gh ...` never falls back to a human login.",
    )
    tok.add_argument("--repo", metavar="OWNER/REPO", help="target repository (default: the push remote)")

    ex = sub.add_parser(
        "exec",
        help="run a command with GH_TOKEN/GITHUB_TOKEN for the repository's agent identity",
        description="Runs the command with the agent's installation token. If no token can be "
        "obtained, the command is not run.",
    )
    ex.add_argument("--repo", metavar="OWNER/REPO", help="target repository (default: the push remote)")
    ex.add_argument("cmd", nargs=argparse.REMAINDER, metavar="-- command ...")
    return parser


def _err(message: str) -> None:
    print(f"countersign: {message}", file=sys.stderr)


def _resolve_token(repo: str | None):
    """(token, exit_code): the token for the target repository, or None and the exit code."""
    from countersign import config, github, identity

    try:
        target = identity.current_target(repo)
        cfg = config.load_config()
        agent = identity.resolve(cfg, target)
        return github.get_token(config.default_paths(), agent, target), EXIT_OK
    except identity.TargetError as exc:
        _err(str(exc))
        return None, EXIT_USAGE
    except (identity.ResolveError, github.NotInstalled) as exc:
        _err(str(exc))
        return None, EXIT_POLICY
    except (config.ConfigError, github.GitHubError) as exc:
        _err(str(exc))
        return None, EXIT_ERROR


def require_human(action: str, args: object = None, repo: str | None = None, summary: str = ""):
    """Run the presence proof for a human-only command. Returns (proof, exit_code); the command
    must stop unless the proof is not None (design 0005)."""
    from countersign import config, presence

    try:
        cfg = config.load_config()
        if cfg.human is None:
            raise presence.PresenceSetupError(
                "no human identity is configured; set it up with `countersign identity add human`"
            )
        proof = presence.require_presence(
            config.default_paths(), cfg.human.signing_key, action, args, repo, summary
        )
        return proof, EXIT_OK
    except KeyboardInterrupt:
        _err(f"{action}: cancelled")
        return None, EXIT_POLICY
    except presence.PresenceError as exc:
        _err(f"{action}: {exc}")
        return None, EXIT_POLICY
    except (config.ConfigError, presence.PresenceSetupError) as exc:
        _err(f"{action}: {exc}")
        return None, EXIT_ERROR


def cmd_presence_check(args: argparse.Namespace) -> int:
    proof, code = require_human("presence check", summary="self-test; changes nothing")
    if proof is None:
        return code
    print(f"presence proved: {proof.principal}, key {proof.fingerprint}, challenge {proof.challenge_sha256[:16]}")
    return EXIT_OK


def cmd_identity_add_human(args: argparse.Namespace) -> int:
    from countersign import config, human, presence

    try:
        result = human.add_human(config.default_paths(), args.key, args.rotate)
    except KeyboardInterrupt:
        _err("identity add human: cancelled")
        return EXIT_POLICY
    except presence.PresenceError as exc:
        _err(f"identity add human: {exc}")
        return EXIT_POLICY
    except (config.ConfigError, presence.PresenceSetupError, human.HumanSetupError) as exc:
        _err(f"identity add human: {exc}")
        return EXIT_ERROR
    print(f"human identity: {result.login} <{result.email}>, key {result.key}.pub")
    print("  " + ("trust anchor created" if result.bootstrapped else
                  "trust anchor rotated" if result.rotated else "trust anchor unchanged"))
    print("  " + ("registered on GitHub as a signing key" if result.registered_now else "already a GitHub signing key"))
    print("  git signs your commits and tags with it (included from your global git config)")
    return EXIT_OK


def _tty_line() -> str:
    with open("/dev/tty") as tty:
        return tty.readline()


def cmd_identity_agent(args: argparse.Namespace) -> int:
    """add agent / scope / grant / rotate-key / remove: presence proof first, then the change."""
    from countersign import agents, config, github, identity

    sub = args.identity_command
    action = {
        "add": f"identity add agent {getattr(args, 'name', '')}",
        "scope": f"identity scope {getattr(args, 'scope_command', '')} {getattr(args, 'agent', '')}",
        "grant": f"identity grant {getattr(args, 'agent', '')} {getattr(args, 'repo', '')}",
        "rotate-key": f"identity rotate-key {getattr(args, 'agent', '')}",
        "remove": f"identity remove {getattr(args, 'agent', '')}",
    }[sub]
    details = {k: v for k, v in vars(args).items() if k not in ("command", "identity_command")}
    proof, code = require_human(action.strip(), details, summary=" ".join(
        f"{k}={v}" for k, v in details.items() if v not in (None, [], False)))
    if proof is None:
        return code
    paths = config.default_paths()
    try:
        cfg = config.load_config(paths)
        if sub == "add":
            agent = agents.add_agent(paths, cfg, args.name, args.owner, args.app_name, args.scope, paste=_tty_line)
            result = f"agent {agent.name}: {agent.git_name}, scopes {', '.join(map(str, agent.scopes))}"
        elif sub == "scope":
            add, rm = (args.scopes, []) if args.scope_command == "add" else ([], args.scopes)
            agent = agents.set_scopes(paths, cfg, args.agent, add, rm)
            result = f"agent {agent.name}: scopes {', '.join(map(str, agent.scopes)) or '(none)'}"
        elif sub == "grant":
            agent = agents.grant(paths, cfg, args.agent, args.repo)
            result = f"agent {agent.name}: scopes {', '.join(map(str, agent.scopes))}"
        elif sub == "rotate-key":
            result = "key replaced" if agents.rotate_key(paths, cfg, args.agent, args.new_key) else ""
        else:
            agents.remove(paths, cfg, args.agent)
            result = ""
    except KeyboardInterrupt:
        _err(f"{action}: cancelled")
        return EXIT_POLICY
    except (agents.AgentPolicyError, identity.TargetError) as exc:
        _err(f"{action}: {exc}")
        return EXIT_POLICY
    except (agents.AgentSetupError, config.ConfigError, github.GitHubError) as exc:
        _err(f"{action}: {exc}")
        return EXIT_ERROR
    from countersign import presence

    presence.append_audit(paths, {"event": action.strip(), "result": result})
    if result:
        print(result)
    return EXIT_OK


def cmd_identity_import(args: argparse.Namespace) -> int:
    from countersign import config, github, human, migrate, presence

    paths = config.default_paths()
    try:
        try:
            has_human = config.load_config(paths).human is not None
        except config.ConfigError:
            if paths.config_file.exists():
                raise
            has_human = False
        if not has_human:
            # First-run bootstrap without an anchor; with one (e.g. created by another tool), a
            # presence proof against it. Either way this writes [human] before the import.
            print("Setting up your human identity first (identity add human).")
            human.add_human(paths)
        else:
            proof, code = require_human("identity import", summary="migrate the legacy agent setup")
            if proof is None:
                return code
        result = migrate.import_agents(paths)
    except KeyboardInterrupt:
        _err("identity import: cancelled")
        return EXIT_POLICY
    except presence.PresenceError as exc:
        _err(f"identity import: {exc}")
        return EXIT_POLICY
    except (config.ConfigError, presence.PresenceSetupError, human.HumanSetupError, migrate.ImportError_,
            github.GitHubError) as exc:
        _err(f"identity import: {exc}")
        return EXIT_ERROR
    presence.append_audit(paths, {"event": "identity import", "imported": list(result.imported),
                                  "skipped": list(result.skipped)})
    for line in result.skipped:
        print(f"skipped {line}")
    if result.shim:
        print(f"{result.shim} now calls `countersign token` (the old helper is gh-app-token.legacy)")
    print("Next: countersign doctor")
    return EXIT_OK


def cmd_adopt(args: argparse.Namespace) -> int:
    from countersign import adopt

    try:
        root = adopt.repo_root()
        modules = [m.strip() for m in args.modules.split(",")] if args.modules else None
        project, exists = adopt.load_or_default(root, args.name, args.maintainer, args.accepted_bot, args.engine, modules)
        plan = adopt.resolve_conflicts(adopt.plan(root, project, exists), args.adopt_existing, args.overwrite)
    except adopt.AdoptError as exc:
        _err(f"adopt: {exc}")
        return EXIT_ERROR
    except Exception as exc:  # noqa: BLE001 - TemplateError and friends: report, write nothing
        _err(f"adopt: {exc}")
        return EXIT_ERROR
    for a in plan.actions:
        if a.status not in ("unchanged", "keep"):
            print(f"  {a.status:9} {a.entry.path}" + (f"  ({a.detail})" if a.detail else ""))
    if plan.project.ejected:
        print(f"  ejected   {', '.join(plan.project.ejected)}")
    if plan.conflicts:
        _err("adopt: conflicts, nothing written. Re-run with --adopt-existing (keep yours) or --overwrite, "
             "or edit the files first.")
        return EXIT_POLICY
    if args.dry_run:
        print("dry run: nothing written")
        return EXIT_OK
    written = adopt.write(plan)
    print(f"wrote {len(written)} file(s); git hooks enabled (core.hooksPath = .githooks)")
    print("Next: review and commit the changes, then `countersign doctor`; a human runs `countersign protect`.")
    return EXIT_OK


def cmd_update(args: argparse.Namespace) -> int:
    from countersign import adopt, publish, update

    if args.as_human and not args.open_pr:
        _err("update: --as-human only applies to --open-pr")
        return EXIT_USAGE
    if args.from_source and (args.branch or args.open_pr):
        _err("update: --from-source updates the current branch; it cannot be combined with --branch or --open-pr")
        return EXIT_USAGE
    branch = before = ""
    try:
        root = adopt.repo_root()
        version = None
        if args.as_human:
            proof, code = require_human("update --open-pr --as-human", {"root": str(root)},
                                        summary="commit, push and open a pull request as you")
            if proof is None:
                return code
        elif args.open_pr:
            publish.check_agent(root)
        if args.branch or args.open_pr:
            branch, before = publish.start_branch(root, __version__)
        if args.from_source:
            src = root / "src" / "countersign"
            if not (src / "templates").is_dir() or not (root / "pyproject.toml").is_file():
                _err("update --from-source only works in a countersign checkout")
                return EXIT_USAGE
            proof, code = require_human("update --from-source", {"root": str(root)},
                                        summary="render this checkout's templates into its live adapters")
            if proof is None:
                return code
            import re

            from countersign import templating

            templating.use_source(src)
            m = re.search(r'__version__ = "([^"]+)"', (src / "__init__.py").read_text())
            version = m.group(1) if m else None
        result = update.run_update(root, args.force, **({"version": version} if version else {}))
    except Exception as exc:  # noqa: BLE001 - UpdateError, TemplateError and friends: report, nothing guessed
        _err(f"update: {exc}")
        if branch:
            _err(f"update: you are on the new branch {branch}; you were on {before}")
        return EXIT_ERROR
    for c in result.changes:
        if c.status != "unchanged":
            print(f"  {c.status:16} {c.path}" + (f" [{c.block}]" if c.block else ""))
    print(f"countersign {result.old_version} -> {result.new_version}: {len(result.written)} file(s) written")
    if result.modified:
        _err("update: locally modified managed content was kept (listed above). Move the change upstream or "
             "into .countersign.toml, `countersign eject <path>` it, or re-run with --force.")
    if branch and not result.written:
        publish.drop_branch(root, branch, before)
        print(f"Nothing to update; back on {before}.")
        return EXIT_POLICY if result.modified else EXIT_OK
    if args.open_pr:
        if result.modified:
            _err(f"update: no pull request opened. The changes are uncommitted on {branch}; resolve the files above first.")
            return EXIT_POLICY
        try:
            publish.open_pr(root, result, branch, args.as_human)
        except publish.PublishError as exc:
            _err(f"update: {exc}")
            return EXIT_ERROR
        return EXIT_OK
    if result.written:
        print("Review, then commit on a branch: `git agent commit -am \"chore(countersign): update to "
              f"{result.new_version}\"` (agents) or `git commit -s -am ...` (humans), and open a PR.")
    return EXIT_POLICY if result.modified else EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    from countersign import adopt, update

    try:
        st = update.status(adopt.repo_root())
    except (update.UpdateError, adopt.AdoptError) as exc:
        _err(f"status: {exc}")
        return EXIT_ERROR
    if args.json:
        print(json.dumps({
            "tool_version": st.tool_version, "pinned_version": st.pinned_version, "hooks_active": st.hooks_active,
            "drift": [{"path": c.path, "block": c.block, "status": c.status} for c in st.drift],
            "pending": [{"path": c.path, "block": c.block, "status": c.status} for c in st.pending],
        }, indent=2))
    else:
        print(f"countersign {st.tool_version} installed; repository pinned to {st.pinned_version}")
        print(f"git hooks: {'active' if st.hooks_active else 'NOT active (run scripts/install-hooks.sh)'}")
        for c in st.drift:
            print(f"  drift    {c.path}" + (f" [{c.block}]" if c.block else "") + f" ({c.status})")
        for c in st.pending:
            print(f"  pending  {c.path}" + (f" [{c.block}]" if c.block else "") + f" ({c.status}; `countersign update`)")
        if not st.drift and not st.pending:
            print("managed content matches the installed version")
    return EXIT_POLICY if st.drift else EXIT_OK


def cmd_eject(args: argparse.Namespace) -> int:
    from countersign import adopt, update

    proof, code = require_human(f"eject {args.path}", {"path": args.path},
                                summary="the project takes ownership; countersign stops updating it")
    if proof is None:
        return code
    try:
        project = update.eject(adopt.repo_root(), args.path)
    except (update.UpdateError, adopt.AdoptError) as exc:
        _err(f"eject: {exc}")
        return EXIT_ERROR
    print(f"ejected: {', '.join(project.ejected)}")
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    from countersign import doctor

    checks = doctor.run_doctor(only_agent=args.identity)
    if args.json:
        print(json.dumps(doctor.as_json(checks), indent=2))
    else:
        for c in checks:
            line = f"{c.status:4}  {c.name}: {c.detail}" if c.detail else f"{c.status:4}  {c.name}"
            print(line + (f"\n        fix: {c.fix}" if c.fix and c.status != doctor.OK else ""))
    return EXIT_ERROR if any(c.status == doctor.FAIL for c in checks) else EXIT_OK


def cmd_override(args: argparse.Namespace) -> int:
    from countersign import config, override, presence

    paths = config.default_paths()
    if args.rule == "list":
        items = override.load_all(paths)
        if args.json:
            print(json.dumps([{"id": o.id, "status": o.status, **o.payload} for o in items], indent=2))
        for o in [] if args.json else items:
            p = o.payload
            print(f"{o.id}  {o.status:13} {p.get('rule', '?')} on {p.get('repo', '?')} until {p.get('not_after', '?')}"
                  f"  ({p.get('reason', '')})")
        if not items and not args.json:
            print("no overrides")
        return EXIT_OK
    if args.rule == "revoke":
        if not args.oid:
            _err("usage: countersign override revoke <id>")
            return EXIT_USAGE
        try:
            gone = override.revoke(paths, args.oid)
        except override.OverrideError as exc:
            _err(str(exc))
            return EXIT_USAGE
        print(f"revoked {args.oid}" if gone else f"no override {args.oid}")
        return EXIT_OK if gone else EXIT_ERROR

    from countersign import identity

    try:
        cfg = config.load_config(paths)
        if cfg.human is None:
            raise presence.PresenceSetupError("no human identity; run `countersign identity add human`")
        repo = "*" if args.all_repos else (args.repo or str(identity.current_target(remote="origin")))
        oid, payload = override.create(paths, cfg.human.signing_key, args.rule, repo, args.duration, args.reason)
    except KeyboardInterrupt:
        _err("override: cancelled")
        return EXIT_POLICY
    except (override.OverrideError, presence.PresenceError) as exc:
        _err(f"override: {exc}")
        return EXIT_POLICY
    except identity.TargetError as exc:
        _err(f"override: {exc}; pass --repo or --all-repos")
        return EXIT_USAGE
    except (config.ConfigError, presence.PresenceSetupError) as exc:
        _err(f"override: {exc}")
        return EXIT_ERROR
    print(f"override {oid}: {payload['rule']} relaxed for {payload['repo']} until {payload['not_after']}")
    print(f"revoke early with: countersign override revoke {oid}")
    return EXIT_OK


def cmd_token(args: argparse.Namespace) -> int:
    from countersign.github import TOKEN_FAILED

    token, code = _resolve_token(args.repo)
    print(token.value if token else TOKEN_FAILED)
    return code


def cmd_exec(args: argparse.Namespace) -> int:
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        _err("usage: countersign exec [--repo owner/repo] -- <command> [args...]")
        return EXIT_USAGE
    token, code = _resolve_token(args.repo)
    if token is None:
        _err(f"not running {cmd[0]!r}: no agent token")
        return code
    env = {**os.environ, "GH_TOKEN": token.value, "GITHUB_TOKEN": token.value}
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execvpe(cmd[0], cmd, env)
    except OSError as exc:
        _err(f"cannot run {cmd[0]!r}: {exc.strerror}")
        return 127
    return EXIT_ERROR  # unreachable


def _mismatches(agent, installations) -> list[str]:
    notes: list[str] = []
    owner = agent.app_owner.lower()
    by_account = {i.account.lower(): i for i in installations}
    for scope in agent.scopes:
        inst = by_account.get(scope.owner.lower())
        if inst is None:
            notes.append(f"scope {scope}: the App is not installed on {scope.owner}")
        elif inst.repository_selection != "all":
            if scope.repo is None:
                notes.append(f"scope {scope}: the App is installed on selected repositories only")
            elif f"{scope.owner}/{scope.repo}".lower() not in {r.lower() for r in inst.repositories}:
                notes.append(f"scope {scope}: the App is not installed on this repository")
    for inst in installations:
        if inst.account.lower() != owner:
            notes.append(f"installed on {inst.account}, which no scope covers (public App?)")
            continue
        if inst.repository_selection == "all":
            if not any(s.repo is None for s in agent.scopes):
                notes.append(f"installed on all repositories of {inst.account}; scopes allow only some")
            continue
        for full in inst.repositories:
            o, _, r = full.partition("/")
            if not any(s.matches(o, r) for s in agent.scopes):
                notes.append(f"installed on {full}, which no scope covers")
    return notes


def cmd_identity_list(args: argparse.Namespace) -> int:
    from countersign import config, github

    try:
        cfg = config.load_config()
    except config.ConfigError as exc:
        _err(str(exc))
        return EXIT_ERROR
    paths = config.default_paths()
    rows = []
    for agent in cfg.agents:
        installations, error = None, None
        if not args.offline:
            try:
                installations = github.list_installations(paths, agent)
            except github.GitHubError as exc:
                error = str(exc)
        rows.append(
            {
                "name": agent.name,
                "app_owner": agent.app_owner,
                "app_slug": agent.app_slug,
                "app_id": agent.app_id,
                "git": {"name": agent.git_name, "email": agent.git_email},
                "scopes": [str(s) for s in agent.scopes],
                "installations": None
                if installations is None
                else [
                    {"account": i.account, "repository_selection": i.repository_selection,
                     "repositories": list(i.repositories)}
                    for i in installations
                ],
                "installation_error": error,
                "mismatches": [] if installations is None else _mismatches(agent, installations),
            }
        )
    human = cfg.human
    if args.json:
        print(json.dumps({
            "human": None if human is None else {
                "github_login": human.github_login, "name": human.name, "email": human.email,
                "signing_key": human.signing_key,
            },
            "agents": rows,
        }, indent=2))
        return EXIT_OK

    if human:
        print(f"human  {human.github_login}  {human.name} <{human.email}>  key {human.signing_key}")
    else:
        print("human  (none; a human runs `countersign identity add human`)")
    if not rows:
        print("agents (none; a human runs `countersign identity add agent`)")
    for row in rows:
        print(f"\nagent  {row['name']}  App {row['app_slug']} (owner {row['app_owner']}, id {row['app_id']})")
        print(f"  commits as  {row['git']['name']} <{row['git']['email']}>")
        print(f"  scopes      {', '.join(row['scopes']) or '(none)'}")
        if row["installation_error"]:
            print(f"  installed   unknown: {row['installation_error']}")
        elif row["installations"] is not None:
            for inst in row["installations"] or [{"account": "(nowhere)", "repository_selection": "",
                                                  "repositories": []}]:
                where = "all repositories" if inst["repository_selection"] == "all" else (
                    ", ".join(inst["repositories"]) or "no repositories")
                print(f"  installed   {inst['account']}: {where}")
        for note in row["mismatches"]:
            print(f"  mismatch    {note}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if args_list and args_list[0] == "guard":
        # Harness hooks call this on every tool call: dispatch before argparse, and import lazily.
        from countersign import guard

        return guard.main(args_list[1:])
    parser = build_parser()
    args = parser.parse_args(args_list)
    if args.command == "token":
        return cmd_token(args)
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "override":
        return cmd_override(args)
    if args.command == "adopt":
        return cmd_adopt(args)
    if args.command == "update":
        return cmd_update(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "eject":
        return cmd_eject(args)
    if args.command == "exec":
        return cmd_exec(args)
    if args.command == "presence":
        if args.presence_command == "check":
            return cmd_presence_check(args)
        parser.parse_args(["presence", "--help"])
    if args.command == "identity":
        if args.identity_command == "list":
            return cmd_identity_list(args)
        if args.identity_command == "import":
            return cmd_identity_import(args)
        if args.identity_command == "add":
            if args.kind == "human":
                return cmd_identity_add_human(args)
            if args.kind == "agent":
                return cmd_identity_agent(args)
            parser.parse_args(["identity", "add", "--help"])
        if args.identity_command == "scope" and not args.scope_command:
            parser.parse_args(["identity", "scope", "--help"])
        if args.identity_command in ("scope", "grant", "rotate-key", "remove"):
            return cmd_identity_agent(args)
        parser.parse_args(["identity", "--help"])
    parser.print_help()
    return EXIT_OK if not args_list else EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
