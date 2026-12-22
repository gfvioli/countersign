#!/bin/sh
# Canonical local verification suite (AGENTS.md §6).
# Run before opening or updating any pull request so CI stays green on the first push.
set -eu

repo_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "$repo_root"

echo "==> Guardrail & ADR automation self-tests"
python3 -m unittest discover -s tools/guardrails -p "test_*.py" -q
python3 -m unittest discover -s tools/adr -p "test_*.py" -q

# Probe with -version: a version-manager shim (mise, asdf) can be on PATH without a usable binary.
if actionlint -version >/dev/null 2>&1 && [ -d .github/workflows ]; then
  echo "==> GitHub Actions workflow lint (actionlint)"
  actionlint -shellcheck=
elif [ -n "${COUNTERSIGN_CI:-}" ]; then
  echo "actionlint is required in CI but was not found on PATH" >&2
  exit 1
fi

# SKELETON: Replace or extend the stack checks below with project-specific flags
# (e.g. `cargo clippy -j 4`, `cargo deny check`, `helm lint`, OpenAPI validation).
if [ -f Cargo.toml ]; then
  echo "==> Rust format, clippy, and test suite"
  cargo fmt --all -- --check
  cargo clippy --workspace --all-targets --all-features --locked -- -D warnings
  cargo test --workspace --all-features --locked
fi

if [ -f pyproject.toml ]; then
  echo "==> Python checks"
  if command -v ruff >/dev/null 2>&1; then
    ruff check .
  fi
  if [ -d tests ]; then
    uv run pytest -q
  fi
fi

echo "==> All local checks passed."
