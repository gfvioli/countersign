"""The `countersign` command line (design 0006).

Wave 1 ships only the entry point; subcommands land with their waves (identity: wave 2,
adopt/update: wave 3, protect/override: wave 4, init TUI: wave 5).
"""

from __future__ import annotations

import argparse
import sys

from countersign import __version__

COMPANION_COMMANDS = (
    "git agent <commit|rebase|cherry-pick|revert|merge|pull|am> ...  commit as the agent's bot",
    "git agent-push [--force-with-lease] [--base <branch>]          push as GitHub-Verified bot commits",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="countersign",
        description="Verified, human-countersigned AI agent workflows for GitHub repositories.",
        epilog="Companion commands installed alongside countersign:\n  "
        + "\n  ".join(COMPANION_COMMANDS),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"countersign {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = sys.argv[1:] if argv is None else argv
    parser.parse_args(args)
    if not args:
        parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
