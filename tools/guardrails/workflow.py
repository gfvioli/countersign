#!/usr/bin/env python3
"""Workflow guardrail engine shared by Antigravity, Claude Code, and pi.

Mechanically enforces the hard boundaries in AGENTS.md across agent harnesses:
  - no-human-commit-or-sign: Agents commit via `git agent-commit` (bot identity, unsigned);
                             never run raw `git commit` as the human or sign on their behalf.
  - no-pr-merge:             Agents open PRs; only the human approves and merges.
  - no-direct-main-push:     Agents push feature branches, never directly to main/master.
  - no-package-publish:      Agents never publish packages or cut GitHub releases.
  - no-ci-cancel:            Agents never cancel running GitHub Actions workflows.
  - no-hook-bypass:          Agents never pass --no-verify or unset core.hooksPath.
  - no-secret-key-access:    Agents never read ~/.ssh/, ~/.config/gfvioli-piagent/, or dump tokens.
  - no-adr-manual-accept:    New ADRs/Amendments start as Proposed; adr-accept.yml marks Accepted.

Exit codes:
  0  allowed (for `antigravity-hook`, always 0 with JSON decision on stdout)
  2  blocked (reason printed to stderr)
  1  engine error (fails closed in every harness adapter)
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

_CMD_START = (
    r"(?:^|[;&|()\n`]|&&|\|\||\$\()\s*"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\$\([^)]*\)|\S+)\s+)*"
    r"(?:(?:sudo|env|command)\s+)*"
)

# Optional `git` top-level flags before the subcommand (`-C dir`, `-c k=v`, `--git-dir=...`, etc.).
_GIT_GLOBAL_OPTS = (
    r"(?:(?:-[Cc]|--git-dir|--work-tree)\s+(?:\"[^\"]*\"|'[^']*'|\S+)\s+"
    r"|--[a-z-]+(?:=(?:\"[^\"]*\"|'[^']*'|\S+))?\s+|-[Ppphv]\s+)*"
)


@dataclass(frozen=True)
class ShellRule:
    id: str
    pattern: re.Pattern[str]
    why: str


SHELL_RULES: tuple[ShellRule, ...] = (
    ShellRule(
        "no-human-commit-or-sign",
        re.compile(
            rf"(?:{_CMD_START}git\s+{_GIT_GLOBAL_OPTS}commit\b"
            rf"|{_CMD_START}git\s+{_GIT_GLOBAL_OPTS}tag\b[^\n;&|]*\s-(?:s|u)\b"
            rf"|{_CMD_START}ssh-keygen\s+[^\n;&|]*-Y\s+sign\b)"
        ),
        "Agents must never author or sign commits as the human; use `git agent-commit -m '...'` (AGENTS.md §5).",
    ),
    ShellRule(
        "no-pr-merge",
        re.compile(
            rf"(?:{_CMD_START}gh\s+pr\s+merge\b"
            r"|\bmergePullRequest\b"
            r"|repos/[^/\s]+/[^/\s]+/pulls/\d+/merge\b)"
        ),
        "Agents propose pull requests; only the human merges them (AGENTS.md §1).",
    ),
    ShellRule(
        "no-direct-main-push",
        re.compile(
            rf"{_CMD_START}git\s+{_GIT_GLOBAL_OPTS}(?:push|agent-push)\b[^\n;&|]*\b(?:origin|upstream)?\s*"
            r"\+?(?:HEAD:)?(?:refs/heads/)?(?:main|master)\b"
        ),
        "Never push directly to main/master; push a feature branch and open a PR (AGENTS.md §1).",
    ),
    ShellRule(
        "no-unsigned-agent-push",
        re.compile(rf"{_CMD_START}git\s+{_GIT_GLOBAL_OPTS}push\b"),
        "Agents must push via `git agent-push` (or `git agent-push --force-with-lease`) so commits are signed on GitHub as gfvioli-piagent[bot] (`Verified`), never unsigned or with a human key (AGENTS.md §5).",
    ),
    ShellRule(
        "no-package-publish",
        re.compile(
            rf"{_CMD_START}(?:cargo\s+publish|uv\s+publish|twine\s+upload|"
            r"npm\s+publish|pnpm\s+publish|yarn\s+publish|gh\s+release\s+create)\b"
        ),
        "Never publish packages or create releases autonomously (AGENTS.md §1).",
    ),
    ShellRule(
        "no-ci-cancel",
        re.compile(rf"{_CMD_START}gh\s+run\s+cancel\b"),
        "Never cancel running CI workflows (AGENTS.md §1).",
    ),
    ShellRule(
        "no-hook-bypass",
        re.compile(
            rf"(?:{_CMD_START}git\s+{_GIT_GLOBAL_OPTS}(?:commit|agent-commit|push|merge)\b[^\n;&|]*--no-verify\b"
            r"|core\.hooksPath\s+(?:\"\"|''|--unset))"
        ),
        "Never bypass git hooks (--no-verify) or disable core.hooksPath (AGENTS.md §1).",
    ),
)

_SECRET_DIR_RE = re.compile(
    r"(?:~|\$HOME|/home/[^/\s'\"]+)/(?:\.config/gfvioli-piagent|\.ssh)(?:/|\b|$)"
)
_APP_TOKEN_ANY_RE = re.compile(r"\bgh-app-token\b")
_APP_TOKEN_ALLOWED_RE = re.compile(
    r"GH_TOKEN=\"?\$\(\s*(?:~|\$HOME|/home/[^/\s)]+)?/\.local/bin/gh-app-token\s*\)\"?\s+"
    r"(?:gh|python3?|uv|curl)\b"
)

_ADR_PATH_RE = re.compile(r"(?:^|/)docs/adr/(?!0000-)(\d{4}-[a-z0-9-]+\.md)$")
_STATUS_ACCEPTED_RE = re.compile(r"^- \*\*Status:\*\* Accepted\b", re.MULTILINE)
_AMENDMENT_ACCEPTED_RE = re.compile(
    r"^## Amendment \([^)\n]*#[0-9]+\)",
    re.MULTILINE,
)

SHELL_TOOLS = {"bash", "run_command", "shell", "exec", "terminal"}
WRITE_TOOLS = {"write", "write_file", "edit", "edit_file", "multi_edit", "create_file"}


@dataclass(frozen=True)
class Violation:
    rule_id: str
    why: str
    detail: str


def _extract_command(tool: str, args: dict) -> str | None:
    for key in ("command", "CommandLine", "cmd"):
        val = args.get(key)
        if isinstance(val, str):
            return val
    if tool.lower() in SHELL_TOOLS:
        return json.dumps(args)
    return None


def _extract_path(args: dict) -> str | None:
    for key in ("Path", "file_path", "path", "TargetFile"):
        val = args.get(key)
        if isinstance(val, str) and val:
            return val
    return None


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


def _check_shell(cmd: str) -> list[Violation]:
    hits: list[Violation] = []
    for rule in SHELL_RULES:
        m = rule.pattern.search(cmd)
        if m:
            hits.append(Violation(rule.id, rule.why, m.group(0).strip()[:120]))

    m_sec = _SECRET_DIR_RE.search(cmd)
    if m_sec:
        hits.append(
            Violation(
                "no-secret-key-access",
                "Never read, list, or modify SSH keys (~/.ssh/) or app credentials (~/.config/gfvioli-piagent/) (AGENTS.md §1).",
                m_sec.group(0),
            )
        )
    elif _APP_TOKEN_ANY_RE.search(cmd):
        scrubbed = _APP_TOKEN_ALLOWED_RE.sub("", cmd)
        if _APP_TOKEN_ANY_RE.search(scrubbed):
            hits.append(
                Violation(
                    "no-secret-key-access",
                    "Only invoke gh-app-token inline as `GH_TOKEN=$(~/.local/bin/gh-app-token) gh ...`; never print or inspect raw tokens.",
                    "gh-app-token",
                )
            )
    return hits


def _check_path_and_edits(tool: str, args: dict) -> list[Violation]:
    hits: list[Violation] = []
    raw_path = _extract_path(args)
    if not raw_path:
        return hits

    expanded = os.path.expanduser(raw_path).replace("\\", "/")
    if "/.config/gfvioli-piagent" in expanded or "/.ssh/" in f"{expanded}/":
        hits.append(
            Violation(
                "no-secret-key-access",
                "Never access private keys or credentials in ~/.ssh/ or ~/.config/gfvioli-piagent/ (AGENTS.md §1).",
                raw_path,
            )
        )
        return hits

    norm = raw_path.replace("\\", "/")
    is_write = tool.lower() in WRITE_TOOLS or bool(_extract_written_chunks(args))
    if is_write and _ADR_PATH_RE.search(norm):
        disk_path = Path(expanded)
        existing = ""
        if disk_path.is_file():
            try:
                existing = disk_path.read_text(encoding="utf-8")
            except OSError:
                existing = ""

        already_accepted = bool(_STATUS_ACCEPTED_RE.search(existing))
        existing_amends = set(_AMENDMENT_ACCEPTED_RE.findall(existing))

        for chunk in _extract_written_chunks(args):
            if not already_accepted and _STATUS_ACCEPTED_RE.search(chunk):
                hits.append(
                    Violation(
                        "no-adr-manual-accept",
                        "Write new ADRs with `- **Status:** Proposed`; `.github/workflows/adr-accept.yml` marks them Accepted on human approval (AGENTS.md §4).",
                        raw_path,
                    )
                )
                break
            new_amends = set(_AMENDMENT_ACCEPTED_RE.findall(chunk)) - existing_amends
            if new_amends:
                hits.append(
                    Violation(
                        "no-adr-manual-accept",
                        "Write ADR amendments as `## Amendment (YYYY-MM-DD, Proposed): ...`; automation records approval (AGENTS.md §4).",
                        next(iter(new_amends)),
                    )
                )
                break

    return hits


def evaluate_tool_call(tool: str, args: dict) -> list[Violation]:
    hits: list[Violation] = []
    cmd = _extract_command(tool, args)
    if cmd is not None:
        hits.extend(_check_shell(cmd))
    hits.extend(_check_path_and_edits(tool, args))
    return hits


def format_violations(hits: list[Violation], where: str) -> str:
    lines = [f"Blocked by workflow guardrails ({where}):"]
    for h in hits:
        lines.append(f"  - [{h.rule_id}] {h.why} (matched: {h.detail})")
    return "\n".join(lines)


def cmd_check_tool(payload: dict) -> int:
    tool = str(payload.get("tool") or "?")
    args = payload.get("input")
    if not isinstance(args, dict):
        args = {}
    hits = evaluate_tool_call(tool, args)
    if hits:
        print(format_violations(hits, f"tool call: {tool}"), file=sys.stderr)
        return 2
    return 0


def cmd_claude_hook(payload: dict) -> int:
    if payload.get("hook_event_name") != "PreToolUse":
        return 0
    tool = str(payload.get("tool_name") or "?")
    args = payload.get("tool_input")
    if not isinstance(args, dict):
        args = {}
    hits = evaluate_tool_call(tool, args)
    if hits:
        print(format_violations(hits, f"tool call: {tool}"), file=sys.stderr)
        return 2
    return 0


def cmd_antigravity_hook(raw: str) -> int:
    """Always exit 0: Antigravity expects JSON decision on stdout."""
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
        hits = evaluate_tool_call(tool, args)
        if hits:
            out = {"decision": "deny", "reason": format_violations(hits, f"tool call: {tool}")}
        else:
            out = {}
    except Exception as exc:  # noqa: BLE001 - fail closed
        out = {
            "decision": "deny",
            "reason": f"workflow guardrail engine error: {exc!r} (failing closed)",
        }
    print(json.dumps(out))
    return 0


USAGE = """usage: workflow.py <command>
  check-tool        stdin: {"tool": ..., "input": {...}}
  claude-hook       stdin: Claude Code PreToolUse JSON
  antigravity-hook  stdin: Antigravity PreToolUse JSON (always exits 0; decision on stdout)
  rules             list active workflow guardrail rules"""


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(USAGE, file=sys.stderr)
        return 1
    cmd = argv[1]
    try:
        if cmd == "check-tool":
            return cmd_check_tool(json.load(sys.stdin))
        if cmd == "claude-hook":
            return cmd_claude_hook(json.load(sys.stdin))
        if cmd == "antigravity-hook":
            return cmd_antigravity_hook(sys.stdin.read())
        if cmd == "rules":
            for r in SHELL_RULES:
                print(f"{r.id:24} {r.why}")
            print(f"{'no-secret-key-access':24} Never read ~/.ssh/, ~/.config/gfvioli-piagent/, or raw app tokens.")
            print(f"{'no-adr-manual-accept':24} Never mark ADRs Accepted by hand; adr-accept.yml owns acceptance.")
            return 0
    except Exception as exc:  # noqa: BLE001 - fail closed
        print(f"workflow guardrail engine error: {exc!r}", file=sys.stderr)
        return 1
    print(USAGE, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
