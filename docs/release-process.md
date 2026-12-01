# Release process

Releases are cut from `development` into `master` by two GitHub Actions
workflows. Nothing is published by hand.

## Branch topology

    development ──┬─────────────────────────────┬──── (ongoing work)
                  │                             │
                  │ release/vX.Y.Z              │ mergeback/vX.Y.Z
                  ▼                             ▲
    master ───────┴── merge commit, tagged vX.Y.Z ──┘

- `development` is the integration branch. Feature PRs target it and are
  **squashed**.
- `master` only ever receives release merges. No hotfixes land on it directly.
- Every release ends with a mergeback PR that returns the release commit to
  `development`. That PR must be merged as a **merge commit** — never squashed,
  never rebased. See [The merge-method rule](#the-merge-method-rule).

## Cutting a release

1. Land everything you want in the release on `development`, each PR adding its
   entry under `## [unreleased]` in `CHANGELOG.md`.
2. Run the **Release · prepare** workflow from the Actions tab, choosing
   `patch`, `minor`, or `major`.

   It refuses to proceed unless `master` is an ancestor of `development` and the
   `Python package` workflow is green on the `development` head.

   It then rewrites `CHANGELOG.md` via `scripts/release.py --bump`: `[unreleased]`
   becomes `[X.Y.Z] - <date>`, a fresh empty `[unreleased]` goes on top, and a
   compare link is added. It pushes `release/vX.Y.Z` and opens a PR into `master`.
3. Review and merge the release PR. **Merge commit**, not squash.
4. **Release · publish** then runs automatically: it tags the merge commit
   `vX.Y.Z`, creates the GitHub Release from the changelog section, and opens the
   mergeback PR into `development`.

   The tag push triggers **Publish 📦 to PyPI** (`publish-to-pypi.yml`).
5. Approve the mergeback PR. It is opened with `RELEASE_TOKEN`, and a PR author
   cannot approve their own PR, so the approver must be a code owner other than the
   token's owner. With *Allow auto-merge* enabled it then merges itself as a merge
   commit. If auto-merge is off, the workflow logs a warning and you must merge it
   manually — **as a merge commit**.

## The merge-method rule

Feature PRs are squashed. **Mergeback PRs must not be** — and must not be
rebase-merged either.

Both a squash and a rebase produce commits with a single parent, so the release
commits on `master` never become reachable from `development`. Two things then
break:

1. `merge-base(development, master)` stays pinned *before* the last release. The
   next release PR therefore diffs across all accumulated release history, and
   both sides insert a new section at the same `## [unreleased]` anchor — so
   `CHANGELOG.md` conflicts, and the conflicted region grows every release.
2. Release tags live only on `master`. `setuptools_scm` derives the version from
   the nearest *reachable* tag, so builds off `development` get versioned from a
   stale tag (at one point `v9.2.3-97-g…` while the real version was 9.8.0).

`release-prepare.yml` gates on this, so drift blocks the *next* release rather
than silently corrupting it.

## Repository settings this process relies on

These are configured in GitHub, not in the repository, so they can be changed
without a PR and the process breaks silently when they are. Keep them as follows.

| Setting | Value | Why |
|---|---|---|
| Rulesets: `required_linear_history` on `development` **and** `master` | **Never enabled** | Linear history forbids merge commits. On `development` it blocks every mergeback; on `master` it forces the release PR to be squashed or rebased. Both used to work only through admin bypass. |
| `master` pull-request rule, allowed merge methods | `merge` only | The merge button can then offer nothing but "Create a merge commit". |
| `development` pull-request rule, allowed merge methods | `merge`, `squash` | Feature PRs are squashed; mergebacks need `merge`. A ruleset cannot tell the two apart, which is why the drift check below exists. |
| Allow auto-merge | On | `release-publish.yml` runs `gh pr merge --auto --merge`; without it a human picks the method and tends to get the default, squash. |
| Default merge commit message | Pull request title | The drift check's "release in flight" grace rule matches the subject `Release vX.Y.Z (#N)` (or GitHub's default `Merge pull request #N from …/release/vX.Y.Z`), and a title makes a mistaken squash self-explanatory. |
| Allow rebase merging | Off | No step of this process wants it, and it breaks ancestry like a squash. |

Two workflows guard the rest:

- **Release · drift check** (`release-drift.yml`) runs on every push to `development`
  and `master` and daily. When `master` is not an ancestor of `development` it opens
  one `release-drift` issue and fails, so drift is seen the same day instead of at
  the next release. It treats a release in flight (open `mergeback/v*` PR for the
  current `master`, or a release merge from the last three hours) as normal. It is
  never a required check.
- **Master guard** (`master-guard.yml`) fails any PR into `master` that does not come
  from a `release/v*` branch of this repository. That is what a contributor
  retargeting a feature PR to `master` looks like (#699), and it leaves a commit on
  `master` that never returns to `development`.

Making `master-pr-source` a **required** check is an admin step, done once the
workflow exists on `master` and has run: a required check that has never run leaves
every PR into `master` waiting on a status that cannot appear. If the workflow ever
breaks, nobody can merge into `master` until an admin disables that ruleset.

Name any hand-made sync PR `sync/master-into-development-*` with the title
"Sync master into development (merge commit only)". A squash keeps the PR title as
the commit message, so a wrong click at least leaves a self-explanatory commit.

## Recovering from drift

If **Release · prepare** fails with:

```
::error::origin/master is not an ancestor of HEAD. The last mergeback was squashed or rebased, ...
```

then a mergeback did not produce a merge commit. Check it:

```bash
git fetch origin
python3 scripts/release.py --check-ancestry origin/master origin/development
git describe --tags origin/development   # should report the latest release
```

Fix it by merging `master` into `development` with a real merge commit — via a PR,
since `development` is protected. No history rewriting and no force pushes are
needed. If a mergeback PR is still open, merging it with *Create a merge commit*
is enough on its own.

If `development` picked up new `## [unreleased]` entries after the squashed
mergeback, this merge will conflict in `CHANGELOG.md` at the `## [unreleased]`
anchor. Resolve it by keeping both sides: the released version section coming
in from `master`, and the entries already on `development` staying under
`## [unreleased]`.

To confirm a mergeback really produced a merge commit, count its parents:

```bash
git rev-list --parents -n1 <mergeback-merge-sha> | wc -w
```

Three means a merge commit (the commit plus two parents). Two means it was
squashed or rebased.

## Local dry run

`scripts/release.py` never tags or pushes. To preview what a release would do to
the changelog:

```bash
uv run python scripts/release.py --bump minor --dry-run
```

Right after a release the `[unreleased]` section is an empty scaffold, so this
reports `error: the [unreleased] section has no entries; nothing to release` and
exits 1. That is the guard doing its job, not a broken script — the same guard
stops **Release · prepare** from cutting an empty release.

To print the notes for an already-released version:

```bash
uv run python scripts/release.py --notes 9.8.0
```
