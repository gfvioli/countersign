"""countersign guard: the L1 rule engine shared by Antigravity, Claude Code and pi (design 0004).

It checks every agent tool call against the hard boundaries in AGENTS.md:
  - no-human-commit-or-sign: commits only via `git agent <commit|rebase|cherry-pick|revert|merge|
                             am|pull>` (bot identity, never the human key); raw forms and signing
                             are blocked.
  - no-pr-merge:             agents open PRs; only humans merge them.
  - no-pr-approve (R19):     agents never approve PRs.
  - no-direct-main-push:     feature branches only, never main/master.
  - no-unsigned-agent-push:  push via `git agent-push` so GitHub signs commits as the agent's App.
  - no-gh-as-human (R16):    `gh` runs only with the agent's token (`countersign exec -- gh ...` or
                             `GH_TOKEN=$(countersign token) gh ...`), never the human's stored login;
                             login/token/secret/variable/ssh-key subcommands are always blocked.
  - no-package-publish:      no publishing or releases.
  - no-ci-cancel:            never cancel CI runs.
  - no-hook-bypass:          no --no-verify, never unset core.hooksPath.
  - human-only-command:      human-only `countersign` commands (design 0005/0006) are refused.
  - no-secret-key-access (R15): credentials are never read or written: the fixed roots below, plus
                             paths the configs *add*; raw tokens are never printed.
  - no-guard-tampering (R11): the live guard, the harness adapters, git hooks, countersign's user
                             config/state and its installation are never written by an agent.
  - no-locked-path-change:   the repository's own `[guard] locked_paths` in `.countersign.toml` are
                             not written without a signed `countersign override` for this rule.
  - no-adr-manual-accept:    ADRs and amendments start Proposed; adr-accept.yml marks them Accepted.
  - project-engine:          every `[guard] extra_engines` entry in `.countersign.toml` must also
                             allow the call (`check-tool` protocol).

Protection never depends on configuration being present or intact: the fixed roots are built in,
and configuration (`~/.config/countersign/config.toml`, the repository's `.countersign.toml`, legacy
`agent.<owner>.appdir` git settings) can only add protected paths.

This file is standard-library only and runs on Python 3.9+ (vendored copies are run by whatever
`python3` a GUI harness finds). It is a guardrail against honest mistakes, not a sandbox.

Exit codes: 0 allowed; 2 blocked (reason on stderr), and also on any engine error, so every
harness fails closed. `antigravity-hook` always exits 0 and prints a JSON decision.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib as _tomllib
else:  # pragma: no cover - exercised by vendored copies on old system Pythons
    _tomllib = None

BLOCK = 2

# --- Shell command structure ---------------------------------------------------------------------

_CMD_START = (
    r"(?:^|[;&|()\n`{]|&&|\|\||\$\()\s*"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\$\([^)]*\)|\S+)\s+)*"
    r"(?:(?:sudo|env|command|exec|nohup|nice|time|xargs|timeout\s+[0-9.]+[smhd]?)\s+)*"
)
# Optional `git` top-level flags before the subcommand (`-C dir`, `-c k=v`, `--git-dir=...`, etc.).
_GIT_GLOBAL_OPTS = (
    r"(?:(?:-[Cc]|--git-dir|--work-tree)\s+(?:\"[^\"]*\"|'[^']*'|\S+)\s+"
    r"|--[a-z-]+(?:=(?:\"[^\"]*\"|'[^']*'|\S+))?\s+|-[Ppphv]\s+)*"
)
_GIT = rf"{_CMD_START}git\s+{_GIT_GLOBAL_OPTS}"
# Subcommand boundary: `merge` but not `merge-base`, `commit` but not `commit-tree`.
_END = r"(?![\w-])"
# Rest of the current simple command (stops at separators).
_REST = r"[^\n;&|]*"


@dataclass(frozen=True)
class ShellRule:
    id: str
    pattern: re.Pattern[str]
    why: str
    # "command": matched against the command with quoted text and heredoc bodies masked out
    #            (plus any nested shell code), so prose like `-m "why not git push"` is not flagged.
    # "raw":     matched against the raw command line (API paths and mutations that may legitimately
    #            appear inside quotes, e.g. `gh api graphql -f query='mutation { mergePullRequest ...'`).
    scope: str = "command"


_COMMIT_CREATING_WHY = (
    "Commit-creating git commands (commit, rebase, cherry-pick, revert, merge, am, pull) would "
    "author or sign as the human; run them as `git agent <subcommand> ...` (or `git agent-commit`). "
    "`git pull --ff-only` and `git merge --ff-only` create no commits and are fine (AGENTS.md)."
)
_GH_AS_HUMAN_WHY = (
    "`gh` would act with the human's stored login. Run it with the agent's token: "
    "`countersign exec -- gh ...` or `GH_TOKEN=$(countersign token) gh ...` (design 0004 R16)."
)
_HUMAN_ONLY_WHY = (
    "This countersign command is human-only: it needs a proof of presence at the human's own "
    "terminal (design 0005). Ask the human to run it."
)

SHELL_RULES: tuple[ShellRule, ...] = (
    ShellRule(
        "no-human-commit-or-sign",
        re.compile(
            rf"(?:{_GIT}(?:commit|rebase|cherry-pick|revert|am){_END}"
            rf"|{_GIT}(?:merge|pull){_END}(?!{_REST}\s--ff-only\b)"
            rf"|{_GIT}tag{_END}{_REST}\s(?:-[asuFm]\b|--(?:annotate|sign|local-user|message|file)\b)"
            rf"|{_CMD_START}ssh-keygen\s+{_REST}-Y\s+sign\b)"
        ),
        _COMMIT_CREATING_WHY,
    ),
    ShellRule(
        "no-pr-merge",
        re.compile(rf"(?:{_CMD_START}gh|__AGENT_GH__)\s+pr\s+merge\b"),
        "Agents propose pull requests; only a human merges them (AGENTS.md).",
    ),
    ShellRule(
        "no-pr-merge",
        re.compile(r"\bmergePullRequest\b|\benablePullRequestAutoMerge\b|repos/[^/\s]+/[^/\s]+/pulls/\d+/merge\b"),
        "Agents propose pull requests; only a human merges them (AGENTS.md).",
        scope="raw",
    ),
    ShellRule(
        "no-pr-approve",
        re.compile(rf"(?:{_CMD_START}gh|__AGENT_GH__)\s+pr\s+review\b{_REST}\s(?:-a|--approve)\b"),
        "Agents never approve pull requests; approval is a human code owner's decision (design 0004 R19).",
    ),
    ShellRule(
        "no-pr-approve",
        re.compile(
            r"(?s)(?:pulls/\d+/reviews\b|PullRequestReview\b).*\bAPPROVE\b"
            r"|\bAPPROVE\b.*(?:pulls/\d+/reviews\b|PullRequestReview\b)"
        ),
        "Agents never approve pull requests; approval is a human code owner's decision (design 0004 R19).",
        scope="raw",
    ),
    ShellRule(
        "no-direct-main-push",
        re.compile(
            rf"{_GIT}(?:push|agent-push){_END}{_REST}(?:[\s:+])(?<!--base\s)"
            r"(?:refs/heads/)?(?:main|master)(?=$|[\s:;&|)])"
        ),
        "Never push directly to main/master; push a feature branch and open a PR (AGENTS.md).",
    ),
    ShellRule(
        "no-unsigned-agent-push",
        re.compile(rf"{_GIT}push{_END}"),
        "Agents push with `git agent-push` (or `git agent-push --force-with-lease`), so GitHub signs "
        "the commits as the agent's App (`Verified`), never unsigned or with a human key (AGENTS.md).",
    ),
    ShellRule(
        "no-gh-as-human",
        re.compile(
            rf"(?:{_CMD_START}gh|__AGENT_GH__)\s+(?:"
            r"auth\s+(?:token|login|logout|refresh|setup-git|switch)\b"
            rf"|auth\s+status\b{_REST}--show-token\b"
            r"|(?:secret|variable|ssh-key|gpg-key)\b)"
        ),
        "Agents never manage `gh` logins, print tokens, or touch secrets, variables or keys (design 0004 R16).",
    ),
    ShellRule(
        "no-gh-as-human",
        re.compile(rf"{_CMD_START}gh{_END}(?!\s+(?:--version|--help|version|help)\b)"),
        _GH_AS_HUMAN_WHY,
    ),
    ShellRule(
        "no-secret-key-access",
        re.compile(rf"{_CMD_START}countersign\s+token\b"),
        "Never print raw tokens: use `countersign exec -- <cmd>` or inline `GH_TOKEN=$(countersign token) <cmd>`.",
    ),
    ShellRule(
        "human-only-command",
        re.compile(
            rf"{_CMD_START}countersign\s+(?:"
            r"identity\s+(?:add|scope|grant|rotate-key|remove|import)\b"
            r"|override\b(?!\s+(?:list|revoke)\b)"
            r"|presence\b"
            rf"|protect\b(?!{_REST}--plan\b)"
            rf"|(?:update|adopt){_REST}--(?:from-source|as-human)\b"
            r"|eject\b"
            r"|init\b)"
        ),
        _HUMAN_ONLY_WHY,
    ),
    ShellRule(
        "no-guard-tampering",
        re.compile(
            rf"{_CMD_START}(?:uv\s+tool\s+(?:install|upgrade|uninstall)\b{_REST}\bcountersign\b"
            rf"|uv\s+tool\s+upgrade\s+--all\b"
            rf"|pipx\s+(?:install|upgrade|uninstall|reinstall)\b{_REST}\bcountersign\b)"
        ),
        "Installing, upgrading or removing countersign swaps the live guard; the human does that (design 0004 R11).",
    ),
    ShellRule(
        "no-package-publish",
        re.compile(
            rf"(?:{_CMD_START}(?:cargo\s+publish|uv\s+publish|twine\s+upload|"
            r"npm\s+publish|pnpm\s+publish|yarn\s+publish|gh\s+release\s+create)"
            r"|__AGENT_GH__\s+release\s+create)\b"
        ),
        "Never publish packages or create releases autonomously (AGENTS.md).",
    ),
    ShellRule(
        "no-ci-cancel",
        re.compile(rf"(?:{_CMD_START}gh|__AGENT_GH__)\s+run\s+cancel\b"),
        "Never cancel running CI workflows (AGENTS.md).",
    ),
    ShellRule(
        "no-hook-bypass",
        re.compile(
            rf"(?:{_GIT}{_REST}\s--no-verify\b"
            r"|core\.hooksPath\s+(?:\"\"|''|--unset)"
            r"|--unset(?:-all)?\s+core\.hooksPath\b)"
        ),
        "Never bypass git hooks (--no-verify) or disable core.hooksPath (AGENTS.md).",
    ),
)

# `gh` with the agent's token is rewritten to a marker before the rules run, so the R16 catch-all
# only sees `gh` invocations that would fall back to the human's stored login.
_AGENT_TOKEN_SOURCE = r"\$\(\s*countersign\s+token(?:\s+--repo\s+[\w.-]+/[\w.-]+)?\s*\)"
_AGENT_TOKEN_ASSIGN_RE = re.compile(
    rf"\b(?:GH_TOKEN|GITHUB_TOKEN)=(?:\"{_AGENT_TOKEN_SOURCE}\"|{_AGENT_TOKEN_SOURCE})(?=\s)"
)
_AGENT_GH_RE = re.compile(r"\b(?:GH_TOKEN|GITHUB_TOKEN)=__AGENT_TOKEN__\s+((?:[A-Za-z_]\w*=\S+\s+)*)gh(?=\s|$)")
_EXEC_GH_RE = re.compile(r"\bcountersign\s+exec\s+(?:--repo\s+[\w.-]+/[\w.-]+\s+)?--\s+gh(?=\s|$)")
# The retired pre-countersign token helper (`identity import` turned it into a shim): agents use
# `countersign exec` or `countersign token` instead, never the helper itself.
_APP_TOKEN_ANY_RE = re.compile(r"\bgh-app-token\b")


def _normalize_agent_gh(cmd: str) -> str:
    cmd = _AGENT_TOKEN_ASSIGN_RE.sub("GH_TOKEN=__AGENT_TOKEN__", cmd)
    cmd = _AGENT_GH_RE.sub(lambda m: f"GH_TOKEN=__AGENT_TOKEN__ {m.group(1)}__AGENT_GH__", cmd)
    return _EXEC_GH_RE.sub("countersign exec -- __AGENT_GH__", cmd)


# --- Shell masking -----------------------------------------------------------------------------
# Shell rules must fire on commands that would actually run, not on prose inside quoted
# arguments or heredoc bodies (commit messages, PR bodies, grep patterns). Quoted text and heredoc
# bodies are blanked out, except code that the shell will still execute, which is re-checked:
#   - `$(...)` / backticks inside double quotes or unquoted heredocs,
#   - the argument of `bash|sh|zsh|dash|ksh -c '...'` and `eval '...'`,
#   - heredoc bodies on a line that invokes a shell (`bash <<EOF`, `cat <<EOF | sh`).
# It does not try to defeat deliberate obfuscation (e.g. `'git' commit`, or a Python subprocess).

_SHELLS = r"(?:bash|sh|zsh|dash|ksh)"
_SHELL_C_BEFORE = re.compile(
    rf"(?:(?:^|[\s;&|(`{{]){_SHELLS}(?:\s+-[A-Za-z]+)*\s+-[A-Za-z]*c[A-Za-z]*\s*"
    r"|(?:^|[\s;&|(`{])eval\s+)$"
)
_SHELL_ON_LINE = re.compile(rf"(?:^|[\s;&|(`{{]){_SHELLS}(?=$|[\s;&|)<])|(?:^|[\s;&|(`{{])eval\b")
_HEREDOC_RE = re.compile(
    r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([A-Za-z_][A-Za-z0-9_]*))"
)
_MAX_NESTING = 5


def _substitutions(text: str) -> list[str]:
    """Return the bodies of `$(...)` and backtick command substitutions in `text`."""
    found: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            found.append(text[i + 2 : j - 1 if depth == 0 else n])
            i = j
        elif text[i] == "`":
            j = text.find("`", i + 1)
            j = n if j == -1 else j
            found.append(text[i + 1 : j])
            i = j + 1
        elif text[i] == "\\":
            i += 2
        else:
            i += 1
    return found


def _mask_shell(cmd: str) -> tuple[str, list[str]]:
    """Blank quoted text and heredoc bodies; return `(masked, nested_code_to_recheck)`."""
    out: list[str] = []
    nested: list[str] = []
    pending: list[tuple[str, bool, bool]] = []  # (delimiter, strip_tabs, quoted)
    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c == "\\" and i + 1 < n:
            out.append(cmd[i : i + 2])
            i += 2
        elif c == "'":
            j = cmd.find("'", i + 1)
            j = n if j == -1 else j
            body = cmd[i + 1 : j]
            if _SHELL_C_BEFORE.search("".join(out[-64:])):
                nested.append(body)
            out.append("'" + re.sub(r"[^\n]", " ", body) + "'")
            i = j + 1
        elif c == '"':
            j = i + 1
            while j < n and cmd[j] != '"':
                j += 2 if cmd[j] == "\\" else 1
            body = cmd[i + 1 : min(j, n)]
            nested.extend(_substitutions(body))
            if _SHELL_C_BEFORE.search("".join(out[-64:])):
                nested.append(re.sub(r'\\(["\\$`])', r"\1", body))
            out.append('"' + re.sub(r"[^\n]", " ", body) + '"')
            i = j + 1
        elif cmd.startswith("<<", i) and not cmd.startswith("<<<", i) and (m := _HEREDOC_RE.match(cmd, i)):
            delim = next(g for g in m.groups()[1:] if g is not None)
            quoted = m.group(4) is None or "\\" in m.group(0)
            pending.append((delim, m.group(1) == "-", quoted))
            out.append(m.group(0))
            i = m.end()
        elif c == "\n" and pending:
            line = "".join(out).rsplit("\n", 1)[-1]
            feeds_shell = bool(_SHELL_ON_LINE.search(line))
            out.append("\n")
            i += 1
            for delim, strip_tabs, quoted in pending:
                body_lines: list[str] = []
                while i < n:
                    e = cmd.find("\n", i)
                    e = n if e == -1 else e
                    line_text = cmd[i:e]
                    i = e + 1
                    if (line_text.lstrip("\t") if strip_tabs else line_text) == delim:
                        break
                    body_lines.append(line_text)
                body = "\n".join(body_lines)
                if feeds_shell:
                    nested.append(body)
                elif not quoted:
                    nested.extend(_substitutions(body))
                out.append("\n" * (len(body_lines) + 1))
            pending = []
        else:
            out.append(c)
            i += 1
    return "".join(out), nested


def _command_views(cmd: str, depth: int = 0) -> list[str]:
    """The masked command plus masked views of every nested piece of executed shell code."""
    masked, nested = _mask_shell(cmd)
    views = [masked]
    if depth < _MAX_NESTING:
        for code in nested:
            views.extend(_command_views(code, depth + 1))
    return views


# --- Protected paths -----------------------------------------------------------------------------

# Never read or written by agents, independent of any configuration (design 0002, R15).
FIXED_SECRET_ROOTS = (
    ".config/countersign/credentials",
    ".cache/countersign/tokens",
    ".ssh",
    ".config/gh",
    ".git-credentials",
)
# Never written by agents: countersign's own config, state and installation (R11).
FIXED_SELF_ROOTS = (
    ".config/countersign",
    ".local/state/countersign",
    ".local/share/uv/tools/countersign",
    ".local/bin/countersign",
    ".local/bin/git-agent",
    ".local/bin/git-agent-commit",
    ".local/bin/git-agent-push",
)
# Repository paths that are always live enforcement: harness adapters and git hooks (R11).
REPO_ADAPTER_DIRS = (".agents", ".claude", ".pi", ".githooks")
REPO_POLICY_FILE = ".countersign.toml"
ENGINE_TIMEOUT = 10  # seconds per project engine

_BOUNDARY = r"(?=$|[/\s'\"`):;&|<>,\]}])"
_PATH_KEYS = ("Path", "file_path", "path", "TargetFile", "notebook_path")
_CONTENT_KEYS = ("Content", "content", "Replacement", "new_string", "newText", "old_string", "oldText")

SHELL_TOOLS = {"bash", "run_command", "shell", "exec", "terminal"}
WRITE_TOOLS = {"write", "write_file", "edit", "edit_file", "multi_edit", "multiedit", "create_file", "notebookedit"}

# A shell command that may write files (heuristic; combined with a protected path in the same call).
_SHELL_WRITER_RE = re.compile(
    rf"{_CMD_START}(?:cp|mv|rm|ln|install|tee|truncate|chmod|chown|touch|mkdir|rmdir|rsync|dd|patch|unzip|tar"
    r"|sed\s+(?:-[A-Za-z]*i|--in-place)|perl\s+-[A-Za-z]*i"
    rf"|git\s+{_GIT_GLOBAL_OPTS}(?:checkout|restore|rm|mv|apply|clean|stash|reset)){_END}"
)


@dataclass(frozen=True)
class Context:
    """What the guard protects for one tool call."""

    home: str
    cwd: str
    repo_root: str | None = None
    secret_paths: tuple[str, ...] = ()  # absolute; never read or written
    write_paths: tuple[str, ...] = ()  # absolute; never written
    locked_paths: tuple[str, ...] = ()  # absolute; written only under a signed override
    engines: tuple[str, ...] = ()  # absolute; project engines dispatched after the built-in rules
    notes: tuple[str, ...] = field(default=())


def _norm(path: str, base: str, home: str) -> str:
    p = path.replace("\\", "/")
    if p == "~" or p.startswith("~/"):
        p = home + p[1:]
    for var in ("$HOME", "${HOME}"):
        if p == var or p.startswith(var + "/"):
            p = home + p[len(var) :]
    if not os.path.isabs(p):
        p = os.path.join(base, p)
    return os.path.normpath(p)


def _find_repo_root(start: str) -> str | None:
    d = Path(start)
    for cand in (d, *d.parents):
        if (cand / ".git").exists():
            return str(cand)
    return None


def _read_toml(path: Path) -> dict:
    try:
        raw = path.read_bytes()
    except OSError:
        return {}
    try:
        if _tomllib is not None:
            return _tomllib.loads(raw.decode("utf-8"))
        return _mini_toml(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 - malformed config only loses *added* protection
        return {}


def _mini_toml(text: str) -> dict:
    """Minimal TOML subset for Python < 3.11: tables, and string / string-array values."""
    data: dict = {}
    table = data
    buf = ""
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip() if '"' not in line and "'" not in line else line.strip()
        if not buf and line.startswith("[") and not line.startswith("[["):
            table = data
            for part in line.strip("[]").split("."):
                table = table.setdefault(part.strip().strip('"'), {})
            continue
        buf = f"{buf} {line}".strip()
        if not buf or "=" not in buf or buf.count("[") > buf.count("]"):
            continue
        key, _, val = buf.partition("=")
        buf = ""
        val = val.strip()
        strings = re.findall(r"\"((?:[^\"\\]|\\.)*)\"|'([^']*)'", val)
        values = [a or b for a, b in strings]
        if val.startswith("["):
            table[key.strip()] = values
        elif values:
            table[key.strip()] = values[0]
    return data


def _string_list(table: object, key: str) -> list[str]:
    if not isinstance(table, dict):
        return []
    val = table.get(key)
    return [v for v in val if isinstance(v, str)] if isinstance(val, list) else []


def _legacy_app_dirs(home: str) -> list[str]:
    """`agent.<owner>.appdir` git settings: the pre-countersign App credentials directories."""
    env = dict(os.environ)
    if os.path.normpath(os.path.expanduser("~")) != home:
        env["HOME"] = home  # tests and explicit contexts read that home's global git config
        env.pop("XDG_CONFIG_HOME", None)
    try:
        res = subprocess.run(
            ["git", "config", "--get-regexp", r"^agent\..*\.appdir$"],
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.split(None, 1)[1] for line in res.stdout.splitlines() if len(line.split(None, 1)) == 2]


def live_engine_dir() -> str:
    return os.path.normpath(str(Path(__file__).resolve().parent))


def build_context(cwd: str | None = None, home: str | None = None) -> Context:
    home = os.path.normpath(home or os.path.expanduser("~"))
    cwd = os.path.normpath(cwd or os.getcwd())
    repo_root = _find_repo_root(cwd)
    notes: list[str] = []

    secret = [os.path.join(home, rel) for rel in FIXED_SECRET_ROOTS]
    write = [os.path.join(home, rel) for rel in FIXED_SELF_ROOTS]
    engines: list[str] = []
    locked: list[str] = []

    user_cfg = _read_toml(Path(home, ".config", "countersign", "config.toml"))
    secret += [_norm(p, home, home) for p in _string_list(user_cfg.get("guard"), "extra_protected_paths")]
    secret += [_norm(p, home, home) for p in _legacy_app_dirs(home)]

    if repo_root:
        write += [os.path.join(repo_root, d) for d in REPO_ADAPTER_DIRS]
        # The repository policy file: it lists the engines and locked paths below, so an agent
        # that could edit it could drop them (design 0004 R11).
        write.append(os.path.join(repo_root, REPO_POLICY_FILE))
        repo_cfg = _read_toml(Path(repo_root, REPO_POLICY_FILE))
        guard_cfg = repo_cfg.get("guard")
        secret += [_norm(p, repo_root, home) for p in _string_list(guard_cfg, "extra_protected_paths")]
        engines = [_norm(p, repo_root, home) for p in _string_list(guard_cfg, "extra_engines")]
        write += engines
        locked = [_norm(p, repo_root, home) for p in _string_list(guard_cfg, "locked_paths")]
        live = live_engine_dir()
        if live == repo_root or live.startswith(repo_root + os.sep):
            # A vendored guard inside the repository is the live guard (adopting repositories).
            # When the installed `countersign guard` runs instead (countersign's own repository),
            # the in-repo copy is ordinary source and stays editable (design 0004 R11).
            write.append(live)
            notes.append(f"live guard: {live}")
        # A locked path that is, is inside, or contains a guard path keeps the guard's protection:
        # an override for locked paths must never reach the guard itself.
        guarded = [p for p in locked if _under(p, tuple(write)) or any(_under(w, (p,)) for w in write)]
        locked = [p for p in locked if p not in guarded]
        write += guarded

    return Context(
        home=home,
        cwd=cwd,
        repo_root=repo_root,
        secret_paths=tuple(dict.fromkeys(secret)),
        write_paths=tuple(dict.fromkeys(write)),
        locked_paths=tuple(dict.fromkeys(locked)),
        engines=tuple(dict.fromkeys(engines)),
        notes=tuple(notes),
    )


def _under(path: str, roots: tuple[str, ...]) -> str | None:
    for root in roots:
        if path == root or path.startswith(root.rstrip("/") + "/"):
            return root
    return None


def _mention_pattern(paths: tuple[str, ...], ctx: Context) -> re.Pattern[str] | None:
    """Regex matching textual mentions of `paths` (absolute, `~`, `$HOME`, any /home/<user>, or
    repository-relative forms)."""
    alts: list[str] = []
    home_prefix = rf"(?:~|\$HOME|\$\{{HOME\}}|/(?:home|Users)/[^/\s'\"]+|{re.escape(ctx.home)})/"
    for p in paths:
        if p == ctx.home or p.startswith(ctx.home + "/"):
            rel = p[len(ctx.home) + 1 :]
            if rel:
                alts.append(home_prefix + re.escape(rel))
        if ctx.repo_root and (p.startswith(ctx.repo_root + "/")):
            rel = p[len(ctx.repo_root) + 1 :]
            alts.append(re.escape(p))
            alts.append(r"(?:(?<=[\s'\"=:(<>,`])|^)(?:\./)?" + re.escape(rel))
        elif not p.startswith(ctx.home + "/"):
            alts.append(re.escape(p))
    if not alts:
        return None
    return re.compile(rf"(?:{'|'.join(alts)}){_BOUNDARY}")


@dataclass(frozen=True)
class Violation:
    rule_id: str
    why: str
    detail: str


_SECRET_WHY = (
    "Never read, list or modify credentials: SSH keys, App private keys, cached tokens, the human's "
    "`gh` login or git credentials (design 0004 R15)."
)
_TAMPER_WHY = (
    "Never modify the live guard, harness adapters, git hooks, or countersign's config, state or "
    "installation (design 0004 R11). Changes to them go through a human."
)
_LOCKED_WHY = (
    "This path is in `[guard] locked_paths` in .countersign.toml. A human edits it, or allows "
    "changes for a while with `countersign override no-locked-path-change` (design 0005)."
)


def _extract_command(tool: str, args: dict) -> str | None:
    for key in ("command", "CommandLine", "cmd"):
        val = args.get(key)
        if isinstance(val, str):
            return val
    if tool.lower() in SHELL_TOOLS:
        # Unknown argument shape: check every string value, one per line (not a JSON dump, whose
        # quoting would hide the commands from the masked command views).
        return "\n".join(_string_values(args))
    return None


def _string_values(obj: object, skip: tuple[str, ...] = ()) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for k, v in obj.items() if k not in skip for s in _string_values(v, skip)]
    if isinstance(obj, (list, tuple)):
        return [s for v in obj for s in _string_values(v, skip)]
    return []


def _extract_paths(args: dict) -> list[str]:
    paths = [args[k] for k in _PATH_KEYS if isinstance(args.get(k), str) and args[k]]
    edits = args.get("edits") or args.get("Edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                paths += [item[k] for k in _PATH_KEYS if isinstance(item.get(k), str) and item[k]]
    return paths


def _extract_written_chunks(args: dict) -> list[str]:
    chunks: list[str] = []
    for key in ("Content", "content", "Replacement", "new_string", "newText"):
        val = args.get(key)
        if isinstance(val, str):
            chunks.append(val)
    edits = args.get("Edits") or args.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                for key in ("Replacement", "new_string", "newText"):
                    val = item.get(key)
                    if isinstance(val, str):
                        chunks.append(val)
    return chunks


def _check_shell(cmd: str, ctx: Context) -> list[Violation]:
    hits: list[Violation] = []
    normalized = _normalize_agent_gh(cmd)
    views = _command_views(normalized)
    seen: set[str] = set()
    for rule in SHELL_RULES:
        if rule.id in seen:
            continue
        for target in ([cmd] if rule.scope == "raw" else views):
            m = rule.pattern.search(target)
            if m:
                hits.append(Violation(rule.id, rule.why, m.group(0).strip()[:120]))
                seen.add(rule.id)
                break

    secret_re = _mention_pattern(ctx.secret_paths, ctx)
    m_sec = secret_re.search(cmd) if secret_re else None
    if m_sec:
        if "no-secret-key-access" not in seen:
            hits.append(Violation("no-secret-key-access", _SECRET_WHY, m_sec.group(0)))
            seen.add("no-secret-key-access")
    elif _APP_TOKEN_ANY_RE.search(cmd):
        if "no-secret-key-access" not in seen:
            hits.append(
                Violation(
                    "no-secret-key-access",
                    "The legacy token helper is retired: use `countersign exec -- <cmd>` or "
                    "`GH_TOKEN=$(countersign token) <cmd>`; never print or inspect raw tokens.",
                    "gh-app-token",
                )
            )
            seen.add("no-secret-key-access")

    for rule_id, why, paths in (
        ("no-guard-tampering", _TAMPER_WHY, ctx.write_paths),
        ("no-locked-path-change", _LOCKED_WHY, ctx.locked_paths),
    ):
        write_re = _mention_pattern(paths, ctx)
        if write_re and rule_id not in seen and write_re.search(cmd):
            hit = _tampering_segment(cmd, write_re)
            if hit:
                hits.append(Violation(rule_id, why, hit))
    return hits


def _segments(code: str) -> list[str]:
    """Split shell code into simple commands on unquoted `;`, `&`, `|` and newlines."""
    out: list[str] = []
    cur: list[str] = []
    quote = ""
    i, n = 0, len(code)
    while i < n:
        c = code[i]
        if c == "\\" and quote != "'" and i + 1 < n:
            cur.append(code[i : i + 2])
            i += 2
            continue
        if quote:
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c in ";&|\n":
            out.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(c)
        i += 1
    out.append("".join(cur))
    return [seg for seg in (x.strip() for x in out) if seg]


def _raw_codes(cmd: str, depth: int = 0) -> list[str]:
    """The command plus every nested piece of executed shell code, unmasked."""
    codes = [cmd]
    if depth < _MAX_NESTING:
        for code in _mask_shell(cmd)[1]:
            codes.extend(_raw_codes(code, depth + 1))
    return codes


def _tampering_segment(cmd: str, write_re: re.Pattern[str]) -> str | None:
    """A protected path written by one simple command: a writer verb (outside quotes) and the path
    (quoted or not) in the same command, or a redirection onto the path. Prose and read-only
    commands elsewhere in the same tool call don't count."""
    redirect = re.compile(r">\|?\s*['\"]?" + write_re.pattern)
    for code in _raw_codes(cmd):
        for seg in _segments(code):
            m = write_re.search(seg)
            if not m:
                continue
            if redirect.search(seg) or _SHELL_WRITER_RE.search(_mask_shell(seg)[0]):
                return m.group(0)
    return None


def _check_paths_and_args(tool: str, args: dict, ctx: Context, is_shell: bool) -> list[Violation]:
    hits: list[Violation] = []
    is_write = tool.lower() in WRITE_TOOLS or bool(_extract_written_chunks(args))

    for raw_path in _extract_paths(args):
        path = _norm(raw_path, ctx.cwd, ctx.home)
        if _under(path, ctx.secret_paths):
            return [Violation("no-secret-key-access", _SECRET_WHY, raw_path)]
        if is_write and _under(path, ctx.write_paths):
            hits.append(Violation("no-guard-tampering", _TAMPER_WHY, raw_path))
        elif is_write and _under(path, ctx.locked_paths):
            hits.append(Violation("no-locked-path-change", _LOCKED_WHY, raw_path))
        if is_write:
            hits.extend(_check_adr_write(raw_path, path, args))

    if not is_shell:
        # Search patterns, globs and other non-content arguments must not reach credentials either.
        secret_re = _mention_pattern(ctx.secret_paths, ctx)
        if secret_re:
            for value in _string_values(args, skip=_PATH_KEYS + _CONTENT_KEYS + ("edits", "Edits")):
                m = secret_re.search(value)
                if m:
                    hits.append(Violation("no-secret-key-access", _SECRET_WHY, m.group(0)))
                    break
    return hits


_ADR_PATH_RE = re.compile(r"(?:^|/)docs/adr/(?!0000-)(\d{4}-[a-z0-9-]+\.md)$")
_STATUS_ACCEPTED_RE = re.compile(r"^- \*\*Status:\*\* Accepted\b", re.MULTILINE)
_AMENDMENT_ACCEPTED_RE = re.compile(r"^## Amendment \([^)\n]*#[0-9]+\)", re.MULTILINE)


def _check_adr_write(raw_path: str, path: str, args: dict) -> list[Violation]:
    if not _ADR_PATH_RE.search(raw_path.replace("\\", "/")):
        return []
    existing = ""
    disk_path = Path(path)
    if disk_path.is_file():
        try:
            existing = disk_path.read_text(encoding="utf-8")
        except OSError:
            existing = ""
    already_accepted = bool(_STATUS_ACCEPTED_RE.search(existing))
    existing_amends = set(_AMENDMENT_ACCEPTED_RE.findall(existing))
    for chunk in _extract_written_chunks(args):
        if not already_accepted and _STATUS_ACCEPTED_RE.search(chunk):
            return [
                Violation(
                    "no-adr-manual-accept",
                    "Write new ADRs with `- **Status:** Proposed`; `.github/workflows/adr-accept.yml` marks "
                    "them Accepted on human approval (AGENTS.md).",
                    raw_path,
                )
            ]
        new_amends = set(_AMENDMENT_ACCEPTED_RE.findall(chunk)) - existing_amends
        if new_amends:
            return [
                Violation(
                    "no-adr-manual-accept",
                    "Write ADR amendments as `## Amendment (YYYY-MM-DD, Proposed): ...`; automation records "
                    "approval (AGENTS.md).",
                    next(iter(new_amends)),
                )
            ]
    return []


def evaluate_tool_call(tool: str, args: dict, ctx: Context | None = None) -> list[Violation]:
    ctx = ctx or build_context()
    hits: list[Violation] = []
    cmd = _extract_command(tool, args)
    if cmd is not None:
        hits.extend(_check_shell(cmd, ctx))
    hits.extend(_check_paths_and_args(tool, args, ctx, is_shell=cmd is not None))
    # One entry per rule keeps the message readable.
    unique: dict[str, Violation] = {}
    for h in hits:
        unique.setdefault(h.rule_id, h)
    return list(unique.values())


def format_violations(hits: list[Violation], where: str) -> str:
    lines = [f"Blocked by countersign guard ({where}):"]
    for h in hits:
        lines.append(f"  - [{h.rule_id}] {h.why} (matched: {h.detail})")
    return "\n".join(lines)


def run_engines(tool: str, args: dict, ctx: Context) -> list[Violation]:
    """Dispatch the call to every `[guard] extra_engines` entry (`check-tool` protocol: normalized
    JSON on stdin; exit 0 allows, anything else blocks with stderr as the reason). A missing,
    crashing or hanging engine blocks: project rules fail closed like the built-in ones."""
    payload = json.dumps({"tool": tool, "input": args, "cwd": ctx.cwd})
    for engine in ctx.engines:
        name = os.path.relpath(engine, ctx.repo_root) if ctx.repo_root else engine
        if not os.path.isfile(engine):
            return [Violation("project-engine", f"guard engine {name} is missing (failing closed).", name)]
        cmd = [sys.executable, engine, "check-tool"] if engine.endswith(".py") else [engine, "check-tool"]
        try:
            res = subprocess.run(cmd, input=payload, capture_output=True, text=True, timeout=ENGINE_TIMEOUT,
                                 cwd=ctx.repo_root or ctx.cwd, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return [Violation("project-engine", f"guard engine {name} could not run: {exc!r} (failing closed).", name)]
        if res.returncode != 0:
            reason = res.stderr.strip() or f"exit {res.returncode}"
            return [Violation("project-engine", f"{name}: {reason}", name)]
    return []


def evaluate_with_engines(tool: str, args: dict, ctx: Context) -> list[Violation]:
    """The built-in rules (minus any covered by a valid signed override), then, only if they allow
    the call, the project engines."""
    return apply_overrides(evaluate_tool_call(tool, args, ctx), ctx, tool) or run_engines(tool, args, ctx)


# --- Signed overrides (design 0005) --------------------------------------------------------------
# Created by the human with `countersign override` (same format as ledge-rs's clean-room lock):
# {payload_bytes, signature} files, signed under this namespace by a key in the trust anchor.
OVERRIDE_NAMESPACE = "countersign-override"
OVERRIDE_MAX_SECONDS = 8 * 3600
NEVER_OVERRIDE = ("no-secret-key-access", "no-guard-tampering", "human-only-command")


def _xdg(ctx: Context, var: str, default: str) -> str:
    return os.environ.get(var) or os.path.join(ctx.home, default)


def _origin_slug(ctx: Context) -> str:
    if not ctx.repo_root:
        return ""
    try:
        res = subprocess.run(["git", "-C", ctx.repo_root, "remote", "get-url", "origin"],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", res.stdout.strip())
    return m.group(1).lower() if m else ""


def _utc(text: str) -> float:
    import calendar
    import time

    return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))


def _signed_by(payload: bytes, signature: str, anchor: str) -> str | None:
    """The trust-anchor principal whose key made `signature` over `payload`, or None."""
    import tempfile

    env = {k: v for k, v in os.environ.items() if k not in ("SSH_AUTH_SOCK", "SSH_ASKPASS", "DISPLAY")}
    with tempfile.TemporaryDirectory() as tmp:
        sig = os.path.join(tmp, "override.sig")
        with open(sig, "w") as fh:
            fh.write(signature)
        try:
            found = subprocess.run(["ssh-keygen", "-Y", "find-principals", "-s", sig, "-f", anchor],
                                   capture_output=True, text=True, timeout=10, env=env, check=False)
            for principal in found.stdout.split():
                ok = subprocess.run(["ssh-keygen", "-Y", "verify", "-n", OVERRIDE_NAMESPACE, "-I", principal,
                                     "-f", anchor, "-s", sig], input=payload, capture_output=True, timeout=10,
                                    env=env, check=False)
                if ok.returncode == 0:
                    return principal
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def active_overrides(rules: set, ctx: Context, now: float | None = None) -> dict:
    """{rule: override id} for valid overrides of `rules` in this repository. Verification (one
    ssh-keygen call) only happens when a rule actually fired."""
    import time

    rules = {r for r in rules if r not in NEVER_OVERRIDE}
    folder = os.path.join(_xdg(ctx, "XDG_STATE_HOME", ".local/state"), "countersign", "overrides")
    anchor = os.path.join(_xdg(ctx, "XDG_CONFIG_HOME", ".config"), "countersign", "credentials", "human",
                          "allowed_signers")
    if not rules or not os.path.isdir(folder) or not os.path.isfile(anchor):
        return {}
    now = time.time() if now is None else now
    slug = None
    found: dict = {}
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                record = json.load(fh)
            payload_bytes = record["payload_bytes"].encode("utf-8")
            payload = json.loads(payload_bytes)
            rule = payload["rule"]
            start, end = _utc(payload["not_before"]), _utc(payload["not_after"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if rule not in rules or rule in found or not (start <= now < end) or end - start > OVERRIDE_MAX_SECONDS:
            continue
        if payload.get("repo") != "*":
            slug = _origin_slug(ctx) if slug is None else slug
            if not slug or str(payload.get("repo", "")).lower() != slug:
                continue
        principal = _signed_by(payload_bytes, str(record.get("signature", "")), anchor)
        if principal and principal == payload.get("created_by"):
            found[rule] = name[:-5]
    return found


def _audit_use(ctx: Context, rule: str, oid: str, tool: str) -> None:
    try:
        path = os.path.join(_xdg(ctx, "XDG_STATE_HOME", ".local/state"), "countersign", "audit.log")
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as fh:
            import time

            fh.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": "override.used",
                                 "rule": rule, "id": oid, "tool": tool, "source": "countersign guard"}) + "\n")
    except OSError:
        pass  # the audit log is a local record; never a reason to block or allow


def apply_overrides(hits: list, ctx: Context, tool: str = "?") -> list:
    """Drop violations covered by a valid override; never-overridable rules always stay."""
    if not hits:
        return hits
    active = active_overrides({h.rule_id for h in hits}, ctx)
    for rule, oid in active.items():
        _audit_use(ctx, rule, oid, tool)
    return [h for h in hits if h.rule_id not in active]


def _check_payload(tool: str, args: object, cwd: object) -> int:
    if not isinstance(args, dict):
        args = {}
    ctx = build_context(cwd if isinstance(cwd, str) and cwd else None)
    hits = evaluate_with_engines(tool, args, ctx)
    if hits:
        print(format_violations(hits, f"tool call: {tool}"), file=sys.stderr)
        return BLOCK
    return 0


def cmd_check_tool(payload: dict) -> int:
    return _check_payload(str(payload.get("tool") or "?"), payload.get("input"), payload.get("cwd"))


def cmd_claude_hook(payload: dict) -> int:
    if payload.get("hook_event_name") != "PreToolUse":
        return 0
    return _check_payload(str(payload.get("tool_name") or "?"), payload.get("tool_input"), payload.get("cwd"))


def cmd_antigravity_hook(raw: str) -> int:
    """Always exit 0: Antigravity expects a JSON decision on stdout."""
    try:
        payload = json.loads(raw)
        if payload.get("hookEventName") != "PreToolUse":
            print("{}")
            return 0
        call = payload.get("toolCall") or {}
        tool = str(call.get("name") or "?")
        args = call.get("args")
        if not isinstance(args, dict):
            args = {}
        cwd = payload.get("cwd")
        hits = evaluate_with_engines(tool, args, build_context(cwd if isinstance(cwd, str) and cwd else None))
        out = {"decision": "deny", "reason": format_violations(hits, f"tool call: {tool}")} if hits else {}
    except Exception as exc:  # noqa: BLE001 - fail closed
        out = {"decision": "deny", "reason": f"countersign guard engine error: {exc!r} (failing closed)"}
    print(json.dumps(out))
    return 0


USAGE = """usage: countersign guard <command>   (vendored: python3 tools/countersign/guard.py <command>)
  check-tool        stdin: {"tool": ..., "input": {...}, "cwd": ...}
  claude-hook       stdin: Claude Code PreToolUse JSON
  antigravity-hook  stdin: Antigravity PreToolUse JSON (always exits 0; decision on stdout)
  rules             list the active rules
  paths             show the protected paths for the current directory"""


def _print_rules() -> None:
    listed: set[str] = set()
    for r in SHELL_RULES:
        if r.id not in listed:
            listed.add(r.id)
            print(f"{r.id:24} {r.why}")
    print(f"{'no-locked-path-change':24} {_LOCKED_WHY}")
    print(f"{'project-engine':24} Every `[guard] extra_engines` entry in .countersign.toml must also allow the call.")
    print(f"{'no-adr-manual-accept':24} Never mark ADRs Accepted by hand; adr-accept.yml owns acceptance.")


def _print_paths() -> None:
    ctx = build_context()
    print("never read or written:")
    for p in ctx.secret_paths:
        print(f"  {p}")
    print("never written:")
    for p in ctx.write_paths:
        print(f"  {p}")
    if ctx.locked_paths:
        print("written only under a signed override (no-locked-path-change):")
        for p in ctx.locked_paths:
            print(f"  {p}")
    if ctx.engines:
        print("project engines:")
        for p in ctx.engines:
            print(f"  {p}")
    for note in ctx.notes:
        print(note)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print(USAGE, file=sys.stderr)
        return BLOCK
    cmd = args[0]
    try:
        if cmd == "check-tool":
            return cmd_check_tool(json.load(sys.stdin))
        if cmd == "claude-hook":
            return cmd_claude_hook(json.load(sys.stdin))
        if cmd == "antigravity-hook":
            return cmd_antigravity_hook(sys.stdin.read())
        if cmd == "rules":
            _print_rules()
            return 0
        if cmd == "paths":
            _print_paths()
            return 0
    except Exception as exc:  # noqa: BLE001 - fail closed
        print(f"countersign guard engine error: {exc!r} (failing closed)", file=sys.stderr)
        return BLOCK
    print(USAGE, file=sys.stderr)
    return BLOCK


if __name__ == "__main__":
    sys.exit(main())
