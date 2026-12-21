# 0003. countersign ships as a `uv tool`; repositories carry managed files pinned to a version and updated by PR

- **Status:** Accepted (2026-12-21, gfvioli; #3)
- **Date:** 2026-12-21

## Context

countersign has a per-machine half (identities, the CLI and TUI, `git agent`) and a per-repository half (guard engine, hooks, harness adapters, CI policy, rules in `AGENTS.md`). Today it is a local folder whose scripts are symlinked into `~/.local/bin`, and repositories get a one-time copy with no update path.

Gian decided (issue #2) that countersign is `uv tool` installable, and that changes to countersign must flow into his app repositories as updates.

## Decision

1. **The tool** is a Python package (`requires-python >= 3.11`). It installs with `uv tool install git+https://github.com/gfvioli/countersign@<tag>` and provides the commands `countersign`, `git-agent` and `git-agent-push`. Releases are human-cut semantic-version tags.
2. **Repositories carry managed files**, vendored and standard-library-only, so CI and harness adapters run them with plain `python3` at a pinned version. Ownership comes in four classes ([design 0003](../design/0003-distribution-and-updates.md)):
   - **managed files**;
   - **managed blocks**, inside project files like `AGENTS.md`;
   - **managed entries**, in JSON settings;
   - **seeded files**, which the project owns after creation.
3. **`.countersign.toml`** (committed) pins the version and holds the project configuration: maintainers, accepted bots, extra guard engines such as a clean-room wall, and required checks. **`.countersign.lock`** records the hash of every managed file and block.
4. **`countersign update`** moves a repository to the installed tool's version on a dedicated branch, as a normal PR, squash-merged ([ADR 0002](0002-squash-merges-and-human-merge-authority.md)). Locally modified managed content is never merged or overwritten silently: the change belongs upstream, in configuration, or in an explicit `eject`. CI fails a PR that modifies managed content outside an update.
5. The TUI depends on **Textual** (MIT), imported lazily. Every other code path uses only the standard library.

## Alternatives considered

- **Merging the skeleton's git history** (`git pull` from countersign, or subtree). Rejected: squash-only merges drop the merge parent, so every update re-conflicts. It would also mix countersign's history into every project.
- **Copier- or Cruft-style 3-way template updates.** Rejected for v0.1: they need the old template plus a merge engine, and they keep local edits to shared rules instead of sending them upstream.
- **Git submodule.** Rejected: hook, harness and CI paths are fixed at the repository root; submodules are easy to leave uninitialized; and version changes are invisible in review.
- **Tool-only, with nothing vendored.** Rejected: CI and every harness adapter would need the exact tool version installed.

## Consequences

- **Positive:**
  - One install per machine; one reviewed PR per countersign upgrade per repository.
  - Every repository states exactly which rules it runs.
  - Project-specific rules (e.g. ledge-rs's clean-room wall) live outside the managed regions and survive updates.
- **Trade-offs / obligations:**
  - countersign must keep managed content and migrations versioned. Breaking changes to managed content need a major version.
  - Projects that want to change a shared rule must do it upstream, or eject the file and own it from then on.
  - countersign adopts itself, so its own repository is the first consumer and test of every release.
