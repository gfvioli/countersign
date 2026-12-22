# Instructions for AI Agents

<!-- SKELETON: Replace <PROJECT_NAME> and the one-paragraph summary below when adopting this repo. -->
You are working on **<PROJECT_NAME>** — <one-sentence project purpose, core stack, and deployment model>.

## Session startup checklist

Start every session by:
1. Reading [docs/status.md](docs/status.md) (concise snapshot of `main`, active decisions, and milestone pointers) and the **`## Handover`** section of the latest log in [docs/sessions/](docs/sessions/README.md).
2. Checking open pull requests for unanswered review comments (including inline review threads) and merge conflicts (`gh pr list --json number,title,mergeable,reviewDecision`).
3. Confirming local git and harness hooks are active (`./scripts/install-hooks.sh` if `git config --get core.hooksPath` is not `.githooks`).
<!-- SKELETON: If this repo has an additional rule-zero policy (e.g. CLEAN_ROOM.md or regulatory wall), add it here as step 0. -->

---

@@{block:core-rules}

---

## 7. Project-specific invariants

<!-- SKELETON: List 3–7 non-obvious invariants that are easy for an agent to break in this repository (e.g., frozen wire formats, trait conformance suites, audit hooks, strict license allowlists, UI screenshot commands). -->
- *Example:* `<Fill in repo-specific invariant 1>`

---

## 8. Repository map

<!-- SKELETON: Keep a crisp 1-line-per-directory map of packages/crates/modules here. -->
- `docs/status.md`: concise live state on `main`, active decisions, and milestone pointers.
- `docs/adr/`: immutable Architecture Decision Records (`Proposed` → auto-`Accepted` on PR approval).
- `docs/design/`: living subsystem design notes.
- `docs/sessions/`: archived session logs and cross-session `## Handover` briefs.
- `scripts/check.sh`: canonical local verification entrypoint (format, lint, types, tests, policy checks).
- `.countersign.toml` / `.countersign.lock`: countersign policy and the record of its managed files (`countersign status`).
- `tools/countersign/`: the vendored guard and ADR automation (managed by countersign).
