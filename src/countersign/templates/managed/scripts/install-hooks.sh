#!/bin/sh
# Enable repository-tracked git hooks (.githooks/commit-msg, .githooks/pre-push).
set -eu

repo_root="$(git rev-parse --show-toplevel)"
git -C "$repo_root" config core.hooksPath .githooks
chmod +x "$repo_root"/.githooks/*
echo "git hooks enabled (core.hooksPath = .githooks): commit-msg (DCO + Conventional Commits), pre-push (main branch & signature guard)"
