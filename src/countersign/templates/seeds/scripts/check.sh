#!/bin/sh
# Canonical local verification suite (AGENTS.md §6).
# Run before opening or updating any pull request so CI stays green on the first push.
set -eu

repo_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "$repo_root"

if actionlint -version >/dev/null 2>&1 && [ -d .github/workflows ]; then
  echo "==> GitHub Actions workflow lint (actionlint)"
  actionlint
fi

# SKELETON: add the project's format, lint, type and test commands here.

echo "==> All local checks passed."
