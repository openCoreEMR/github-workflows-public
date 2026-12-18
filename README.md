# github-workflows-public

Reusable GitHub Actions workflows for the openCoreEMR organization, hosted in a public repo so that public caller repos can use them. (GitHub blocks public repos from calling reusable workflows in private/internal repos.)

Consumers reference workflows here as:

```yaml
uses: opencoreemr/github-workflows-public/.github/workflows/<name>.yml@<ref>
```

## Caller permissions

When invoking these reusable workflows, the **caller** must declare the permissions the workflow needs. Org policy on `openCoreEMR` requires explicit caller-side declarations even when the reusable workflow declares its own internally. Omit them and the job never starts (`startup_failure` with empty logs).

| Workflow | Required caller permissions |
|----------|-----------------------------|
| `actionlint.yml` | `contents: read` |
| `base-image-digests.yml` | `contents: read`, `id-token: write` |
| `conventional-pr-title.yml` | `pull-requests: read` |
| `dclint.yml` | `contents: read` |
| `hadolint.yml` | `contents: read` |
| `opentofu.yml` | `contents: read`; also `id-token: write` with `private-module-sources: true` |
| `php-composer-script.yml` | `contents: read` |
| `php-tests.yml` | `contents: read` |
| `release-please-reusable.yml` | `contents: write`, `pull-requests: write` |
| `release-please-auto-merge.yml` | `contents: read`, `pull-requests: write` |
| `vendor-contracts.yml` | `contents: read`, `id-token: write` |

Example:

```yaml
jobs:
  conventional-pr-title:
    uses: openCoreEMR/github-workflows-public/.github/workflows/conventional-pr-title.yml@<tag>
    permissions:
      pull-requests: read
```

Each reusable's header comment shows the full recommended caller stanza, including the required `permissions:` block.

## Versioning

Releases are managed by [release-please](https://github.com/googleapis/release-please) using the openCoreEMR fork ([release-please-action](https://github.com/openCoreEMR/release-please-action)), which creates annotated tags by default. Conventional commits to `main` automatically open a release PR; merging that PR creates an annotated tag and GitHub release.

Pin to a specific version tag (e.g. `@1.0.0`). Pinning to `@main` works but may break without warning.

## Path filters live in the caller, not the reusable

GitHub evaluates `on: push.paths` and `on: pull_request.paths` *before* the reusable is invoked, so the reusable only sees `workflow_call` and cannot influence whether the workflow runs at all. Scope the caller's `push` trigger with an appropriate `paths:` filter — running every PHP linter on every CSS-only push wastes both runner minutes and reviewer attention. Do not put `paths:` on `pull_request` for a check you require: a PR outside the filter skips the workflow, the required check never reports, and the merge stalls pending.

Each reusable workflow file has a header comment with the recommended caller stanza (including paths). Copy from there.

Two rules of thumb:

1. **Include `composer.json` in every PHP linter caller.** The linters are invoked through composer scripts (`composer phpstan`, `composer phpcs`, etc.), so a change to `composer.json` can change what runs. For anything that runs `composer install`, also include `composer.lock`.
2. **Don't put a `paths` filter on `tests.yml`.** Tests depend on too many runtime assets (templates, SQL, config, fixtures) to safely enumerate, and missing a real test failure costs more than running tests on a docs-only PR.

And as a general rule, include the caller's own workflow file in the `push` paths so the job re-runs whenever the caller changes.

## Workflows

### `release-please-reusable.yml`

Wraps the openCoreEMR release-please-action fork. Callers provide a `release-please-config.json` and a `.release-please-manifest.json`. The action creates annotated tags by default; set `"annotated-tag": false` in the config to opt out and get the lightweight tag the GitHub Releases API creates instead. The reusable workflow does not tag or release anything itself; it only invokes the action. Outputs include `releases_created`, `release_created`, `tag_name`, `version`, and `paths_released` so caller jobs can `needs:` the release-please job and gate on a release being created. A sixth output, `release_outputs`, carries the action's entire step-outputs object serialised as JSON, including the per-component keys named `<path>--<key>` (root-package keys are unprefixed) that the outputs above cannot express — in a multi-component manifest setup `paths_released` says *which* paths released, but only `release_outputs` says what tag or version each one got. Parse it with `fromJSON` and index the key you want:

```yaml
jobs:
  release-please:
    uses: openCoreEMR/github-workflows-public/.github/workflows/release-please-reusable.yml@<tag>
    permissions:
      contents: write
      pull-requests: write
    secrets: inherit

  deploy-web:
    needs: release-please
    if: ${{ fromJSON(needs.release-please.outputs.release_outputs)['apps/web--release_created'] == 'true' }}
    uses: ./.github/workflows/deploy.yml
    with:
      release_tag: ${{ fromJSON(needs.release-please.outputs.release_outputs)['apps/web--tag_name'] }}
```

`release_outputs` is always a parseable JSON object, even on a push that released nothing. Beyond the named outputs above it carries, for example, `prs_created`, `pr` and `prs`, and per released path `sha`, `html_url`, `upload_url`, `major`/`minor`/`patch` and `body` (the full release notes text). That list is illustrative, not exhaustive — the full key set is whatever the pinned action's `outputReleases()` and `outputPRs()` emit, so it can change when the action ref is bumped. `body` makes the blob large, and all of a job's outputs together must fit GitHub's 1 MB per-job output limit (50 MB across a whole workflow run), so prefer the named outputs above when they already answer the question.

Treat `body`, `pr`, `prs` and `name` as untrusted text: they come from commit messages and PR titles. Pass them to a script through `env:` — never interpolate them directly into a `run:` block.

The job runs in a repo-wide `release-please-reusable` concurrency group with `queue: max` and without `cancel-in-progress`, so overlapping pushes (a burst of merges, or a single push GitHub delivers twice) wait their turn instead of racing to update the release PR branch. Each queued run reads the branch's current HEAD, so a run that starts after its commit has been overtaken finds nothing left to do. The job times out after 30 minutes so a hung run cannot hold the group indefinitely. Don't declare a concurrency group of the same name in the caller; caller and callee would deadlock on it.

Inputs:

| Name                   | Type   | Default                          | Description                              |
|------------------------|--------|----------------------------------|------------------------------------------|
| `config-file`          | string | `release-please-config.json`     | Path to the release-please config        |
| `manifest-file`        | string | `.release-please-manifest.json`  | Path to the release-please manifest      |
| `runs-on`              | string | `ubuntu-latest`                  | Runner label                             |
| `checkout-fetch-depth` | number | `0`                              | `fetch-depth` for `actions/checkout`     |
| `environment`          | string | `''`                             | GitHub environment to run the job in; empty runs it in none. Named, the job requires an App token |
| `expected-app-slug`    | string | `''`                             | Slug of the App whose token the job must mint; empty checks nothing. Required when `environment` is named |

Secrets:

| Name              | Required | Description                                                                                                             |
|-------------------|----------|-------------------------------------------------------------------------------------------------------------------------|
| `token`           | no       | Pre-minted token for checkout and release-please. Falls back to App-minted token, then `GITHUB_TOKEN`.                  |
| `app-client-id`   | no       | GitHub App Client ID. Overrides the org-level `RELEASE_PLEASE_CLIENT_ID` variable. Paired with `app-private-key`.       |
| `app-private-key` | no       | GitHub App private key (PEM). Overrides the org-level `RELEASE_PLEASE_PRIVATE_KEY` secret. Paired with `app-client-id`. |

Callers in the `openCoreEMR` org should use `secrets: inherit`. The reusable workflow reads the org variable `RELEASE_PLEASE_CLIENT_ID` (auto-inherited) and the org secret `RELEASE_PLEASE_PRIVATE_KEY` (forwarded by `inherit`), mints a short-lived App installation token, and uses it for checkout and release-please. PRs opened by the App identity trigger downstream `pull_request` workflows; PRs opened by the default `GITHUB_TOKEN` do not (GitHub anti-recursion).

A caller that wants the App key out of reach of its repo's branch workflows can hold `RELEASE_PLEASE_PRIVATE_KEY` as an environment secret instead, and, for a release App of the repository's own, the App's client ID as the environment variable `RELEASE_PLEASE_CLIENT_ID`. Create an environment whose deployment branches admit only the default branch, store them there, pass the environment's name, and pass the secret. Passing it **by name** is recommended, since it hands the called workflow this one secret; `secrets: inherit` works too, but hands over every secret the caller can read. No workflow on another branch can then read the key, but any workflow on the default branch can name the environment, so the key is as protected as the default branch and its review rules:

```yaml
jobs:
  release-please:
    uses: openCoreEMR/github-workflows-public/.github/workflows/release-please-reusable.yml@<sha> # <version>
    permissions:
      contents: write
      pull-requests: write
    with:
      environment: release-please
      expected-app-slug: <the App's slug>
    secrets:
      RELEASE_PLEASE_PRIVATE_KEY: ${{ secrets.RELEASE_PLEASE_PRIVATE_KEY }}
```

A job that `uses:` a reusable workflow cannot declare `environment:` itself, which is why the reusable job takes it as an input. The caller must still pass the secret: one it does not pass reaches the job empty, with no error ([GitHub docs](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows)). Passed by name, it resolves to the environment's value ahead of the organization's secret of the same name, and the environment's `RELEASE_PLEASE_CLIENT_ID` comes ahead of the org variable. Secrets passed as `app-client-id` / `app-private-key` still override both.

With an environment named, the job fails and names what is missing if no App token is minted; it does not fall back to `token` or `GITHUB_TOKEN`, since a release PR opened as `github-actions` runs no checks and a tag ruleset that admits only the App refuses its tag. With `expected-app-slug`, it also fails when the token is another App's, such as the organization's shared App through a misspelled environment or a missing client ID; with `environment` named, `expected-app-slug` is required, so that case cannot fail open. Callers that pass neither run exactly as before, fallbacks included.

The job holds the App key, so every action it runs is pinned to a full commit SHA, and only the mint step reads the key; pin this workflow by SHA too. The tests check each pin's form, not that it is the release it names: when bumping a pin, check the SHA against the upstream tag, and review the action's `dist/` diff between the two SHAs, since that is the code that runs.

The pinned action ref (`openCoreEMR/release-please-action` at the commit of `v5.0.0-oce.9`) is hardcoded — GitHub Actions does not allow expressions in `uses:` references, so it can't be a workflow input.

### `release-please-auto-merge.yml`

Approves and merges the caller's open release PR, so each releasable change on the default branch becomes a release without a person merging the release PR. The release App cannot approve its own PR, so `github-actions[bot]` approves it with the job's `GITHUB_TOKEN`, which needs the org or repository setting that lets Actions approve pull requests. The release App's token then merges it, because a merge made with `GITHUB_TOKEN` starts no workflows, so release-please would never tag it.

The bot approves only a PR the release App opened from a `release-please--branches--` branch, and only when every path its head commit changes is a `CHANGELOG.md`, or a `package.json`, `pyproject.toml`, `uv.lock`, `Chart.yaml` or `.release-please-manifest.json` that changes nothing but its own version. The job reads the two git trees and parses each of those files before and after: the parsed documents may differ only at the file's own version (the top-level `version` of a `package.json`, say, or in `uv.lock` the version of a package built from the repository), the text may differ only in version numbers, and each version must move as the manifest moves it. A dependency's `version` never passes as the release's, however its line is written. Checking a `Chart.yaml` uses `yq`, which GitHub's runner images carry; without it the job refuses the PR. Anything else fails the job, which takes the PR out of the merge queue and turns off its auto-merge, so a writer's push to the release branch does not ride in on the bot's approval. A push made after a run's check is not seen until the next run, the same as any approval that stands after a push.

With a merge queue, the PR is queued once its checks pass, by the method the queue sets. As for any queued PR, each required Actions check must also run on `merge_group`, or the queue waits on a check that never reports. Without one, the PR merges with a merge commit, which the repository must allow (every openCoreEMR repository allows only that method): a PR that can merge now is merged now, and one still waiting on required checks gets auto-merge, which the repository must also allow. Run it after release-please, and after any job that pushes to the release branch:

```yaml
jobs:
  release-please:
    uses: openCoreEMR/github-workflows-public/.github/workflows/release-please-reusable.yml@<tag>
    permissions:
      contents: write
      pull-requests: write
    secrets: inherit

  auto-merge-release:
    needs: release-please
    uses: openCoreEMR/github-workflows-public/.github/workflows/release-please-auto-merge.yml@<tag>
    permissions:
      contents: read
      pull-requests: write
    secrets: inherit
```

It finds the release PR itself instead of reading release-please's outputs, so a run that left the PR unchanged still merges one an earlier run could not. A component's first release, which adds its entry to an empty manifest, has no earlier version to move from, so the job refuses it and a person merges that one. It reads the manifest only at the default path, `.release-please-manifest.json` in the repository root, and refuses the release PR of a caller that sets `manifest-file` to another. A caller that keeps the App key in an environment passes `environment`, `expected-app-slug` and the secret by name, as for `release-please-reusable.yml`.

### `base-image-digests.yml`

Keeps a Dockerfile's base images current when upstream rebuilds a tag without changing it. A `FROM` line pinned as `tag@sha256:…` keeps building the bytes it was pinned to, while the tag moves on to rebuilds that carry OS security fixes, and eventually a new Debian release when the tag names none. Dependabot proposes a new digest under an unchanged tag only while GitHub leaves its `docker_digest_only_update_suppression` experiment off, so this workflow does not rely on it. Where Dependabot does open the same move, whichever pull request merges first leaves the other with nothing to change. On a schedule, the workflow asks each image's registry which digest the tag names now and, when any moved, opens a pull request from a new branch, `base-image-digests/refresh-<run id>-<attempt>`, that moves the pins. The commit goes through the GitHub API, which signs it. The default `fix(deps)` title makes release-please cut a release that ships the rebuilt base. While one is open, later runs open no other and list what they found in the job summary.

It reads every `FROM` in the tracked files matching the `dockerfiles` pathspecs. Only a reference written `[registry/]repository:tag@sha256:<hex>` counts; a stage name and `scratch` are left alone, and any other reference (no tag, no digest, a build argument) is listed as skipped in the job summary. Each lookup is a manifest `HEAD` request, which Docker Hub does not count against its pull limit, with an anonymous token where the registry asks for one, so it covers public images only. An image that can't be resolved fails the run after the pull request is opened, and the job summary names it. Building the image is what checks the new digest: BuildKit refuses bytes that do not match it.

#### Inputs

| Name                | Type   | Default                          | Description |
|---------------------|--------|----------------------------------|-------------|
| `dockerfiles`       | string | `Dockerfile*` and `**/Dockerfile*` | Git pathspecs naming the Dockerfiles, one per line |
| `title-prefix`      | string | `fix(deps)`                      | Conventional Commits type and scope for the pull request title and commit |
| `octo-sts-identity` | string | `base-image-digests`             | The caller's trust policy under `.github/chainguard/` |

#### What the caller needs

- `oce-ci-bot` installed on the repository, and a trust policy at `.github/chainguard/base-image-digests.sts.yaml`. The workflow's header shows one. The pull request comes from that app's token because a pull request opened with `GITHUB_TOKEN` starts none of the repository's checks. This workflow is public, so the policy's pins to the caller's own workflow on `main` are what keep other repositories from using it.
- A `uses:` line pinned to a release tag of this repository, such as `@1.7.0`. The header's policy admits this workflow only at a numeric tag (`refs/tags/[0-9.]+`). Under a branch or a `v`-prefixed tag the check still runs, but the first run that finds a moved digest fails when octo-sts refuses the token.
- A pull request check that builds the image, so a rebuilt base that breaks the build turns the pull request red.

### `vendor-contracts.yml`

Tells a repository when a vendor changes an API it calls directly. The repository pins what it depends on: a copy of the vendor's spec, a jq extract of one, or the SHA-256 of a script the vendor serves at run time. On a schedule, the workflow cuts each one again from upstream. When any differ, it opens a pull request from a new branch, `vendor-contracts/upstream-<run id>-<attempt>`, and the repository's own tests decide whether the change breaks anything. No run moves an existing branch. While a vendor-contracts pull request is open, later runs open no other and list what they found in the job summary; the next run after it merges or closes picks those changes up. The commit goes through the GitHub API, which signs it.

Only what the repository uses counts. A jq extract changes only when its output changes, so a vendor that publishes a new product in the same spec file opens nothing. The `$source`, `$fetched` and `$<input>Source` values the workflow hands each filter are ignored when comparing, as top-level keys of the filter's object, so an unchanged contract keeps the commit it was last reviewed at. A source that can't be read fails the run after the pull request is opened, and the job summary names it.

Vendor SDKs installed from a lockfile don't belong here: Dependabot already tracks them.

#### Manifest

`.github/vendor-contracts.yaml` in the caller (the `manifest` input changes the path):

```yaml
contracts:
  # A jq extract of one file in a GitHub repository, cut at its default branch's head.
  - name: payments-list-claims
    pinned: tests/fixtures/payments/list-claims.json
    source: {github: example-vendor/openapi, path: claims.json}
    extract: tests/fixtures/payments/list-claims.jq
  # A filter that reads a second file gets it as `--slurpfile core` and `$coreSource`.
  - name: payments-reports
    pinned: tests/fixtures/payments/reports.json
    source: {github: example-vendor/openapi, path: reports.json}
    extract: tests/fixtures/payments/reports.jq
    inputs:
      core: {github: example-vendor/openapi, path: core.json}
  # A byte-for-byte copy.
  - name: soap-service-wsdl
    pinned: src/vendored/Service.wsdl
    source: {url: 'https://api.example.com/Service.asmx?WSDL'}
  # The digest of a script nobody can pin.
  - name: checkout-js
    pinned: vendor-contracts/checkout.js.sha256
    source: {url: 'https://static.example.com/checkout.js'}
    extract: sha256
```

A jq filter prints one JSON object. It receives `$source` (a permalink to the commit it read), `$fetched` (the UTC date) and, for each extra input, `$<input>Source`; record them as top-level keys so the pinned file says where it came from. Those top-level keys are the only ones a change ignores. Filters run with only `PATH` in their environment, and pins may not sit under `.git/` or `.vendor-contracts-src/`.

#### Inputs

| Name                | Type   | Default                        | Description |
|---------------------|--------|--------------------------------|-------------|
| `manifest`          | string | `.github/vendor-contracts.yaml` | The caller's manifest |
| `title-prefix`      | string | `chore(vendor-contracts)`      | Conventional Commits type and scope for the pull request title and commit |
| `octo-sts-identity` | string | `vendor-contracts`             | The caller's trust policy under `.github/chainguard/` |

#### What the caller needs

- `oce-ci-bot` installed on the repository, and a trust policy at `.github/chainguard/vendor-contracts.sts.yaml`. The workflow's header shows one. The pull request comes from that app's token because a pull request opened with `GITHUB_TOKEN` starts none of the repository's checks. This workflow is public, so the policy's `workflow_ref` pin to the caller's own workflow on `main` is what keeps other repositories from using it.
- A test that reads each pinned file, so a change upstream turns the pull request red when it matters.

### `opentofu.yml`

Checks an OpenTofu module: a merge-conflict-marker scan, then `tofu fmt -check -recursive`, `tofu init -backend=false`, `tofu validate` and `tofu test`, the last four run in `working-directory`. The conflict-marker step runs `git grep` over every tracked file in the repo, not just `working-directory`, because `tofu fmt` only notices markers in OpenTofu files and a conflicted `.gitignore` or workflow would otherwise pass. It matches only the exact 7-character markers at the start of a line (`<<<<<<<` and `>>>>>>>` followed by a space or end of line, `=======` alone on its line, and the diff3 `|||||||`). Install uses `opentofu/setup-opentofu` with its output wrapper disabled, so `tofu` behaves as the plain binary.

Known limits:

- A line of exactly `=======` (for example a setext Markdown heading underline below a 7-character title) fails the conflict-marker check.
- A guard step fails the run when `working-directory` contains no `.tf`, `.tofu`, `.tf.json` or `.tofu.json` file, because `tofu init`, `validate` and `test` all exit 0 on an empty directory.
- `tofu init` downloads modules even with `-backend=false`. Without `private-module-sources`, module sources must be fetchable without credentials (public registry or public `https://` sources).

Path filters belong in the caller (see above); the header comment of the workflow has the recommended stanza. Do not put `paths:` on the caller's `pull_request`, or a skipped run leaves a required check missing.

Inputs:

| Name                | Type   | Default         | Description                                                                                                  |
|---------------------|--------|-----------------|--------------------------------------------------------------------------------------------------------------|
| `tofu-version`      | string | `~1.10.0`       | OpenTofu version or semver range, as accepted by setup-opentofu. The default matches `required_version = "~> 1.10.0"`. |
| `working-directory` | string | `.`             | Directory containing the module, relative to the repo root                                                   |
| `runs-on`           | string | `ubuntu-latest` | Runner label                                                                                                 |
| `private-module-sources` | boolean | `false` | Fetch private org module sources (`git@github.com:` or `ssh://git@github.com/`) with an octo-sts token. The calling job must also grant `id-token: write`. |

Private module sources: a module that calls private org modules sets `private-module-sources: true`, and its calling job grants `id-token: write` next to `contents: read` (the header comment has the stanza). Before `tofu init`, the job trades its GitHub OIDC token at the org's octo-sts for an `oce-ci-bot` token, under the `ci-tofu-modules` trust policy in openCoreEMR/.github, and rewrites `git@github.com:` and `ssh://git@github.com/` to https with that token. It removes the rewrite from git config once `tofu init` finishes, so `validate` and `test` run without it. The policy grants `contents: read` on the module repositories it lists, and admits this workflow only at a release tag, so callers must pin a tag. A module that starts calling a private module not on that list needs it added to the policy first. Dependabot runs work too: they get no secrets, but they do get an OIDC token.

The job declares no `permissions:` of its own, so it runs with exactly what the calling job grants. GitHub checks a reusable job's permissions against its caller when the run starts, even for a job an `if:` would skip, so a job-level `id-token: write` would break every caller that grants only `contents: read`.

This repo tests the workflow with `opentofu-selftest.yml`, which calls it against the mocked fixture module in `tests/opentofu/` (a `mock_provider` test, so no credentials and no real resources) on every PR to `main`. Its `scripts` job also extracts the `run:` blocks of the conflict-marker, OpenTofu-files, OIDC-guard, and private-source rewrite steps from `opentofu.yml` with `yq` and runs them against scratch inputs, so a regression in any of them fails the PR. The selftest cannot mint a real module token: the trust policy admits only release tags of `opentofu.yml`, and a PR run is not one.
