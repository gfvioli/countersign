#!/bin/sh
# Canonical local verification suite (AGENTS.md §6).
# Run before opening or updating any pull request so CI stays green on the first push.
set -eu

repo_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "$repo_root"

echo "==> ADR automation self-tests"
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
    PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -q
  fi

  # Vendored guards run under whatever python3 a GUI harness finds (design 0003): keep the guard
  # working on the oldest supported interpreter. Needs uv (it fetches Python 3.9 on demand).
  if uv --version >/dev/null 2>&1; then
    echo "==> Guard on Python 3.9 (vendored-copy floor)"
    PYTHONPATH=src uv run --quiet --no-project --python 3.9 \
      python -m unittest discover -s tests -p "test_guard.py" -q
  fi

  # Install the package the way users do (`uv tool install`; a plain venv when uv is absent) into a
  # scratch directory, then re-run the git-agent suites against the installed entry points.
  echo "==> Packaged commands (install + git agent suites)"
  pkg_tmp="$(mktemp -d)"
  trap 'rm -rf "$pkg_tmp"' EXIT
  if uv --version >/dev/null 2>&1; then
    UV_TOOL_DIR="$pkg_tmp/tools" UV_TOOL_BIN_DIR="$pkg_tmp/bin" uv tool install --quiet --no-cache .
    pkg_python="$pkg_tmp/tools/countersign/bin/python"
    pkg_bin="$pkg_tmp/bin"
  else
    python3 -m venv "$pkg_tmp/venv"
    "$pkg_tmp/venv/bin/python" -m pip install --quiet --disable-pip-version-check .
    pkg_python="$pkg_tmp/venv/bin/python"
    pkg_bin="$pkg_tmp/venv/bin"
  fi
  for cmd in countersign git-agent git-agent-commit git-agent-push; do
    [ -x "$pkg_bin/$cmd" ] || { echo "packaged command missing: $cmd" >&2; exit 1; }
  done
  "$pkg_bin/countersign" --version
  # Every template must ship in the wheel (dot-directories included).
  "$pkg_python" -c 'from countersign.templating import selftest; print("templates render:", selftest())'
  # Installed guard (how this repository's adapters run it): the in-repo guard is source and stays
  # editable, while adapters stay protected (design 0004, "R11: which guard is live").
  guard_exit() {
    printf '{"tool":"write","input":{"path":"%s","content":"x"}}' "$1" \
      | "$pkg_bin/countersign" guard check-tool 2>/dev/null && echo 0 || echo $?
  }
  [ "$(guard_exit tools/countersign/guard.py)" = 0 ] || { echo "installed guard protects in-repo source" >&2; exit 1; }
  [ "$(guard_exit .claude/settings.json)" = 2 ] || { echo "installed guard lets adapters be written" >&2; exit 1; }
  COUNTERSIGN_BIN_DIR="$pkg_bin" "$pkg_python" -m unittest discover -s tests -p "test_agent_*.py" -q
fi

echo "==> All local checks passed."
