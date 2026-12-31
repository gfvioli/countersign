# Releasing countersign

[release-please](https://github.com/googleapis/release-please) keeps a release PR open with the next version and `CHANGELOG.md`, built from the Conventional Commit titles on `main`.

**To release:** review, approve and squash-merge that PR. The next workflow run creates the `vX.Y.Z` tag and the GitHub release. Nothing is published to a package index: users install with `uv tool install git+https://github.com/gfvioli/countersign@vX.Y.Z`.

Merging the release PR is the release decision, so only a human does it. Agents never merge it.

## Versions

- Before 1.0.0, `feat` and breaking changes raise the minor version and `fix` raises the patch version.
- The release PR changes the version in `src/countersign/__init__.py`, `.countersign.toml` and `.countersign.lock` together. Do not change it by hand.
- Development versions must be written `X.Y.Z-devN`. release-please cannot replace the `X.Y.Z.devN` spelling.

## One-time setup (human)

The workflow is skipped until step 4 is done.

1. **Create a GitHub App** used only for releases (GitHub → Settings → Developer settings → GitHub Apps). Turn the webhook off. Repository permissions: **Contents**, **Pull requests** and **Issues**, all read and write. Generate a private key and install the App on this repository only.
2. **Create the environment `release`** (repository Settings → Environments). Under deployment branches, allow only `main`.
3. **Add the environment secret `RELEASE_APP_PRIVATE_KEY`** with the contents of the key file, then delete the downloaded file.
4. **Add the repository variable `RELEASE_APP_CLIENT_ID`** with the App's client ID (Settings → Secrets and variables → Actions → Variables).
5. **Accept the App's commits:** add `<app-slug>[bot]` to `[agents] accepted_bots` in `.countersign.toml`.
6. **Sign-off:** add `"signoff": "<app-slug>[bot] <<bot-user-id>+<app-slug>[bot]@users.noreply.github.com>"` at the top level of `release-please-config.json`, so release commits pass the DCO check (R3). An agent can do this once the App exists.

When the tag ruleset is applied (#4), the release App needs to be allowed to create `v*` tags.
