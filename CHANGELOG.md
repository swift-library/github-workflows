# Changelog

## Unreleased

- `policy.yml` checks pull requests by their title, added lines and paths only. Commit verification, committer identity, Conventional Commit subjects and attribution trailers are checked on each new default-branch commit and on the commit selected for manual dispatch, so merge commits that update a pull request and external contributors' commits pass.
- **Breaking:** `policy.yml` no longer takes the `dependabot-exception` input. Pull requests are not checked commit by commit, and default-branch commits carry no trailers. Remove the input from callers.
- **Breaking:** `policy.yml` accepts `.agent/agents.yaml` in place of `.agent/agents.json`.
- **Breaking:** Remove `scripts/publish-template.py` following retirement of `swift-package-template`.

## 0.1.1

- `policy.yml` accepts the agents CLI's tracked instruction files: `.agent/instructions/`, `.agent/agents.json` and `.agent/agents.resolved`. Other `.agent/` paths, including private directories nested under the units, stay private execution files. The declaration and lock may name agent IDs such as `codex` without an allowed product term.

## 0.1.0

- Add reusable `swift-package.yml` validation for formatting, compilers with default traits, additional trait sets on the first compiler, Linux, Apple platforms, DocC, terminal demo recording, and repository commands.
- Add `swift-package-release.yml` to verify accepted commits and signed tags and publish changelog release notes.
- Add `policy.yml` source checks and `organization.yml` membership, metadata, and settings checks.
- Add the `select-toolchain` action to select installed Xcode versions and optionally install official Swift releases.
- Add package template publication from producer releases through `scripts/publish-template.py` (#4).
