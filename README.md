# .github

Shared GitHub Actions, Renovate preset and community health files for orbitmesh-project.

## Release action

`actions/release` turns the `## [Unreleased]` section of a hand-written `CHANGELOG.md` into a release: it works out the next version, renames the section, commits, tags, creates the GitHub Release and starts the build workflows that run on the tag.

Call it from a `workflow_dispatch` workflow in the repository:

```yaml
name: Release

on:
  workflow_dispatch:
    inputs:
      bump:
        type: choice
        default: auto
        options: [auto, patch, minor, major]
      version:
        description: Explicit version, e.g. 1.4.0 (overrides the bump)
        type: string
      dry-run:
        type: boolean
        default: true

permissions:
  contents: write
  actions: write
  checks: read
  statuses: read

jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: orbitmesh-project/.github/actions/release@v1
        with:
          bump: ${{ inputs.bump }}
          version: ${{ inputs.version }}
          dry-run: ${{ inputs.dry-run }}
          dispatch: build.yml
```

Inputs: `bump`, `version`, `changelog`, `tag-prefix` (default `v`), `branch`, `dry-run` (default `true`), `ci-check` (`required`, `warn` or `skip`), `create-release`, `dispatch`, `bump-command` (shell command run before the release commit, with `$VERSION` and `$TAG`), `paths` (only count the commits that touch these paths, for a component of a monorepo), `token`.

Tags pushed with the workflow token do not start other workflows, so the workflows listed in `dispatch` are started explicitly on the new tag. They need a `workflow_dispatch` trigger.

With `bump: auto`, the commits since the last tag decide the bump: `feat` is a minor, `fix`, `security`, `perf`, `refactor` and `deps` are a patch, a `!` or a `BREAKING CHANGE` is a major (a minor while the version is 0.x). `docs`, `test`, `ci`, `build` and `chore` alone do not release.

## Renovate preset

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["github>orbitmesh-project/.github"]
}
```

Updates run every day before 6am (America/Toronto), wait three days after publication, use semantic commits (`security` for vulnerability fixes), pin GitHub Actions to digests, and merge by themselves when CI is green except for major versions.
