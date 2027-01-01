# 0005: Human-only actions, proof of presence and signed overrides

- **Status:** Draft
- **Date:** 2026-12-21
- **Modules:** `countersign.presence`, `countersign.override`, `tools/countersign/guard.py` (override check)

## Problem & Scope

Some actions must only ever be taken by a human:
- applying rulesets;
- creating or extending agent identities;
- temporarily relaxing a guard rule.

An agent runs in the same shell environment as the human, so it can answer any `Confirm? [y/N]` prompt, pipe `yes`, or edit a config flag. countersign needs a confirmation that an agent **cannot produce**, and a safe replacement for "please disable the guard for a while" (requested on 2026-12-21 for a credential migration, which in the end the guard handled without being disabled).

Out of scope: protecting against a human who willingly hands an agent their passphrase ([0004](0004-enforcement-layers.md), trust assumptions).

## Design & Invariants

### Human-only commands

`protect --apply`, `identity add|remove|grant|scope|rotate-key|import`, `override` (except `override list|revoke`), `presence check` (a self-test), `init` (it runs `identity add`), `eject` (it edits the protected `.countersign.toml`), `update --open-pr --as-human` (it uses the human's signature and `gh` login), and `update --from-source` (it renders agent-editable source into the live adapters, [0004](0004-enforcement-layers.md) "R11: which guard is live").

They are enforced twice:
- **L1:** the guard blocks agents from invoking them.
- **The command itself:** it requires a presence proof. This holds even when the guard isn't loaded, such as in an unsupported harness.

### Proof of presence

The proof reuses the one credential an agent can never use: the human's **passphrase-protected SSH signing key**. It is the same key that makes commits `Verified` as the human ([0002](0002-identities-and-credentials.md)).

1. **Terminal check.** Open `/dev/tty`. Without a controlling terminal, refuse: "human-only action needs an interactive terminal". Agent tool shells normally have none.
2. **Key check.** Refuse if the private key opens with an empty passphrase (`ssh-keygen -y -P ""` succeeds).
3. **Show the action on `/dev/tty`:** what will happen, on which repository, and a short digest. This way a human never types the passphrase "blind" for something an agent started.
4. **Build a challenge:** canonical JSON of `{action, args_sha256, repo, host, nonce (32 random bytes), issued_at}`.
5. **Sign it** with:
   ```
   ssh-keygen -Y sign -n countersign-presence -f <private key>
   ```
   run with `SSH_AUTH_SOCK`, `SSH_ASKPASS` and `DISPLAY` removed and `SSH_ASKPASS_REQUIRE=never`. **ssh-agent is deliberately bypassed**, so a key the human loaded into an agent session cannot be used silently. ssh-keygen asks for the passphrase on the terminal.
6. **Verify** with `ssh-keygen -Y verify -n countersign-presence -I <human email> -f <trust anchor> -s <sig>` over the exact canonical JSON byte string that was signed (never re-serializing a parsed dictionary). Accept only signatures less than 120 s old, then proceed.
7. **Record it** in the audit log: time, action, repository, key fingerprint, and the challenge digest.

Hardware-backed keys (`ed25519-sk`, which need a touch) work unchanged and are recommended for maintainers.

**Trust anchor:** `~/.config/countersign/credentials/human/allowed_signers`, written by `identity add human`. It lives under the protected credentials root, so neither the guard nor this command takes the human principal from `config.toml` (which is write-protected by the guard in L1, but writable in unsupported harnesses where L1 is not loaded). Otherwise an agent in an unsupported harness could point `config.toml` at a key it controls and forge proofs.

**First-run bootstrap (`identity add human` and `identity import`):** on a fresh machine where `credentials/human/allowed_signers` does not exist yet, these two commands run without a pre-existing trust anchor, subject to four checks: (1) `/dev/tty` must be open; (2) the generated or imported private key must refuse an empty passphrase (`ssh-keygen -y -P ""` fails); (3) the user must complete one live `ssh-keygen -Y sign` test signature with that key on `/dev/tty` (`SSH_AUTH_SOCK` cleared) **before** `allowed_signers` is written; and (4) the public key must be registered on GitHub for `[human] github_login`. Once `credentials/human/allowed_signers` exists, replacing or rotating it (`identity add human --rotate`) requires a presence proof verified against the **existing** trust anchor first.

In the TUI, Textual suspends the app around step 5, so ssh-keygen owns the terminal.

### Signed overrides (the safe "disable the guard for a while")

```sh
countersign override <rule-id> --repo <owner/repo> --for 30m --reason "migrate credentials"
```

- It is human-only. `--for` is at most 8 h; `--repo` defaults to the current repository, and `--all-repos` must be given explicitly.
- **Single passphrase prompt:** rather than prompting once for `countersign-presence` and again for `countersign-override`, `countersign override` runs the same `/dev/tty` + empty-passphrase + cleared-`SSH_AUTH_SOCK` ceremony **once**, signing the canonical override JSON bytes directly under `-n countersign-override` and verifying `< 120 s` freshness on `not_before` against the trust anchor before writing `~/.local/state/countersign/overrides/<id>.json` (`{payload_bytes, signature}` for `{rule, repo, not_before, not_after, reason, nonce, created_by}`).
- **The guard, when a rule matches**, looks for an override that:
  - verifies its detached signature over the stored `payload_bytes` against the trust anchor;
  - has `not_before ≤ now < not_after`;
  - names this rule;
  - names this repository (compared case-insensitively; if a shell command targets a different repository via `git -C <dir>`, a repo-scoped override for the outer working directory does not apply), or all repositories (`*`).

  If one exists, the call is allowed and the use is appended to the audit log. Verification runs only on rule hits (one `ssh-keygen -Y verify`, a few ms).
- **Never overridable:** `no-secret-key-access` (R15), L1 guardrail/hook self-protection (R11 writes to `.agents/`, `.claude/`, `.pi/`, `.githooks/`, `tools/countersign/`, `~/.config/countersign/`, `~/.local/state/countersign/`), and the human-only command rule. Credentials, guard integrity, and presence must never depend on an override.
- **Overrides only affect L1.** L3 and L4 rules change only through reviewed configuration and `protect`.
- `countersign override list` shows active overrides; `override revoke <id>` deletes one. Anyone, including an agent, may revoke, which only fails safe.
- **As built (#21):**
  - The id is the first 16 hex digits of the payload's SHA-256. Timestamps are UTC `YYYY-MM-DDTHH:MM:SSZ`. `--repo` defaults to the `origin` remote's `owner/repo`. Paths follow `XDG_STATE_HOME` and `XDG_CONFIG_HOME`.
  - The guard checks overrides only for rules that fired. It verifies with `ssh-keygen -Y find-principals` and then `-Y verify`, and the principal must equal `created_by`. Each use is written to the audit log as `override.used`.
  - The file format is **shared with ledge-rs's clean-room lock** (`tools/clean-room/lock.py`, guarapiche-labs/ledge-rs#236), so either tool reads the other's overrides.
  - Until #32 is decided, R11 (`no-guard-tampering`) is in the never-overridable list. It includes `[guard] extra_engines`.
  - `[guard] locked_paths` have their own overridable rule, `no-locked-path-change` (#31), because they are project files, not part of the guard.

An agent cannot forge an override (no key), extend one (`not_after` is signed), or reuse one elsewhere (rule and repository are signed). It can delete one, which only makes the guard stricter.

### Audit log

`~/.local/state/countersign/audit.log` is append-only JSON lines. It records:
- presence proofs;
- overrides created, used and revoked;
- `protect` applies;
- identity changes.

The guard protects the state directory from agent writes. It is a local record for the human, not tamper-proof evidence. The tamper-proof record of what reached GitHub is the PR provenance summary ([0004](0004-enforcement-layers.md) R1).

### Failure modes

| Failure | Behavior |
| --- | --- |
| No terminal (CI, agent shell, `nohup`) | Refuse with a clear message; never fall back to a `y/N` prompt |
| Passphrase typed wrong 3× | ssh-keygen fails; nothing applied; logged |
| Clock jumps (sleep/resume) | Proof window is 120 s and override windows are checked against wall time; a skewed clock can only shorten an override |
| Trust anchor missing or unreadable | Human-only commands refuse (except first-run `identity add human` / `identity import`, which bootstrap the anchor after a live `/dev/tty` test signature); overrides are ignored (the guard stays strict); `doctor` explains |
| Key rotated | `identity add human --rotate` rewrites the trust anchor (itself proved with the *old* key); overrides signed with the old key stop verifying |

## Alternatives considered

- **`[y/N]` prompt, or `--yes` typed by the human.** Rejected: an agent can produce either.
- **TTY check alone.** Rejected: a pseudo-terminal is easy to allocate.
- **GitHub web re-authentication** (device flow or browser confirmation). Rejected as the main mechanism: the human may click through out of habit, it needs network access, and it proves "someone with this browser session", not "the key holder". `protect --apply` still uses the human's `gh` login for the API calls themselves.
- **OS mechanisms** (sudo, polkit). Rejected: not portable, sudo credential caching lets agents piggy-back, and it would make countersign need root.
- **A guard kill switch (environment variable or file).** Rejected: an agent can set either. Signed, scoped, expiring overrides give the same convenience without handing agents the switch.

## References / Sources

| Source | Accessed | What it informed |
| --- | --- | --- |
| `ssh-keygen(1)`, sections on `-Y sign` / `-Y verify` and the `allowed_signers` format (OpenSSH manual pages) | 2026-12-21 | Namespaced signatures, verification against `allowed_signers`, passphrase prompt on the terminal |
| [Textual: App guide, "Suspending"](https://textual.textualize.io/guide/app/) | 2026-12-21 | Handing the terminal to ssh-keygen from the TUI |
| Session of 2026-12-21 (request to disable the guard; empty `GH_TOKEN` falling back to the human's login) | 2026-12-21 | Motivation for signed overrides and for R16 |
