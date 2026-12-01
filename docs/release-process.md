# Release process

Releases are cut from `development` by two GitHub Actions workflows. Nothing is
published by hand, and nothing is ever merged into `master` through a PR:
`master` is only ever **fast-forwarded** to a commit that is already on
`development`.

## Branch topology

    development ──●──●──●──────────R──●──●──── (ongoing work)
                         \        ↗  ╎
          release/vX.Y.Z  ●──────┘   ╎  squash-merged PR (CHANGELOG bump)
                                     ╎
    master ──────────────────────────R  fast-forward, tagged vX.Y.Z

- `development` is the integration branch. Every PR targets it and is
  **squashed** — including the release PR.
- `master` points at the latest release. It moves only when **Release ·
  publish** fast-forwards it to the release commit `R`, together with the tag.
  So `master` is an ancestor of `development` at every moment.
- There is no mergeback: the release commit is created on `development` in the
  first place.

## Cutting a release

1. Land everything you want in the release on `development`, each PR adding its
   entry under `## [unreleased]` in `CHANGELOG.md`.
2. Run the **Release · prepare** workflow from the Actions tab, choosing
   `patch`, `minor`, or `major`.

   It refuses to proceed unless the `Python package` workflow is green on the
   `development` head (and, as a sanity check, unless `master` is an ancestor of
   `development`).

   It then rewrites `CHANGELOG.md` via `scripts/release.py --bump`: `[unreleased]`
   becomes `[X.Y.Z] - <date>`, a fresh empty `[unreleased]` goes on top, and a
   compare link is added. It pushes `release/vX.Y.Z` and opens a PR into
   `development` (or updates the open one, when re-run for the same version).
3. Review the release PR and merge it with **Squash and merge**. Merging *is*
   the release decision.
4. **Release · publish** then runs automatically on the merged commit `R` (the
   PR's `merge_commit_sha`, never `development`'s later head):
   1. waits up to 20 minutes for the `Python package` run on `R` and refuses to
      continue unless it succeeded;
   2. checks that `master` is an ancestor of `R`;
   3. pushes, **atomically**, `master` fast-forwarded to `R` and the annotated
      tag `vX.Y.Z` on `R`;
   4. creates the GitHub Release from the changelog section.

   The tag push triggers **Publish 📦 to PyPI** (`publish-to-pypi.yml`).

If more PRs landed on `development` after the release PR was opened, they are in
`R` and ship with the release — the release PR's own CI never saw them, which is
why publish gates on CI for `R`. Either move their changelog entries into the
release section on the release branch before merging, or close the release PR
and re-run **Release · prepare**.

## Why fast-forward

The old flow merged a release PR into `master` with a merge commit and then
needed a *mergeback* PR to return that commit to `development`, again as a merge
commit. Every time someone used the default *Squash and merge* button on either
PR, `master` fell off `development`'s history: the next release PR conflicted in
`CHANGELOG.md`, and `setuptools_scm` versioned development builds from a stale
tag (at one point `v9.2.3-97-g…` while the real version was 9.8.0). Guarding the
merge method took a drift check, a master guard, auto-merge and several
repository settings, and it still went wrong.

With a fast-forward the release commit *is* a `development` commit, so:

- there is no merge method to get wrong — every PR is squashed;
- there is no mergeback PR and no window where `master` is ahead of
  `development`;
- the release tags are always reachable from `development`.

The cost is that `master` no longer changes through a reviewed PR (the review
happens on the release PR into `development`), and the workflow needs an
identity allowed to push to `master` and create `v*` tags.

## Repository settings this process relies on

These are configured in GitHub, not in the repository, so they can change
without a PR. Keep them as follows.

| Setting | Value | Why |
|---|---|---|
| `master` ruleset: *Restrict updates* (plus *Restrict deletions*, *Block force pushes*) | On, with a **dedicated bypass actor** | Only Release · publish may move `master`. A non-fast-forward push is rejected by git itself, since the workflow never forces. |
| Tag ruleset for `refs/tags/v*`: restrict creation, update and deletion | On, same bypass actor | Only Release · publish may create release tags, and a published tag never moves. |
| Bypass actor | A GitHub App or deploy key (recommended); today the admin who owns `RELEASE_TOKEN` | Release · publish pushes with `RELEASE_TOKEN`, so that identity must be able to bypass both rulesets. An owner's admin bypass works, but it ties releases to one person's account and lets that PAT push anywhere; move to an App/deploy key scoped to this job. |
| `RELEASE_TOKEN` secret | Credential of the bypass actor | Pushes made with the default `GITHUB_TOKEN` do not trigger `publish-to-pypi.yml`, and `GITHUB_TOKEN` cannot bypass rulesets. |
| `development` pull-request rule, allowed merge methods | `squash` only (once the migration below is complete) | Nothing in this process needs a merge commit any more. Squash-only also makes `R` a single commit. |
| Allow rebase merging | Off | No step of this process wants it. |

`required_linear_history` on `development` is now harmless (no step creates a
merge commit there), but it would get in the way of [recovering from
drift](#recovering-from-drift) by merging `master` back.

Two workflows guard the rest:

- **Release · drift check** (`release-drift.yml`) runs on every push to
  `development` and `master` and daily. When `master` is not an ancestor of
  `development` it opens one `release-drift` issue and fails. There is no grace
  period: with a fast-forward release, the invariant holds at every moment. It is
  never a required check.
- **Master guard** (`master-guard.yml`) fails every PR into `master` with
  "master is updated by Release · publish only", so a contributor retargeting a
  feature PR (#699) sees the mistake on the PR. The ruleset is what actually
  blocks the merge.

## Failures and re-runs

Release · publish is idempotent and works on the fixed commit `R`, so the answer
to almost every failure is **fix the cause, then re-run the failed workflow
run** (Actions → the run → *Re-run all jobs*). Do not re-run Release · prepare
for a release whose PR is already merged.

| Failure | State | What to do |
|---|---|---|
| CI on `R` was slow, flaky, or did not finish within 20 minutes | Nothing pushed | Re-run the `Python package` run for `R` until it passes, then re-run Release · publish. |
| CI on `R` genuinely fails | Nothing pushed, but `development`'s CHANGELOG already shows `[X.Y.Z]` | `R` must not be released. Land the fix on `development`, then push a branch named `release/vX.Y.Z` from the new `development` head that moves the fix's changelog entry into the `[X.Y.Z]` section, open it as a PR into `development` and squash-merge it. That merge triggers Release · publish for the new commit. |
| `master is not an ancestor of the release commit` | Nothing pushed | Someone pushed to `master` directly. See [Recovering from drift](#recovering-from-drift), then re-run. |
| `git push --atomic` rejected | Nothing pushed (atomic) | Usually a missing ruleset bypass for the `RELEASE_TOKEN` identity, or `master` moved between fetch and push. Fix and re-run. |
| `vX.Y.Z already exists on <sha>` | Nothing pushed | The tag was created by hand or by an earlier release on another commit. A published tag must not move; bump to a new version instead. |
| GitHub Release creation failed | `master` and tag pushed, PyPI upload triggered | Re-run: the push step sees `master` and the tag already at `R` and skips them, then the Release is created (or updated). |
| `publish-to-pypi.yml` failed | Tag exists | Re-run that workflow run; it uses `skip-existing`. |

Partial pushes cannot happen: `master` and the tag move together or not at all.
If `master` already contains `R` (a re-run after success, or after a later
release), the push step never rewinds it.

## Recovering from drift

Drift — `master` not an ancestor of `development` — now only happens when
something reached `master` without going through `development`: a direct push
by an admin, or a PR merged into `master` despite the guard. Release · publish
then refuses to fast-forward, and the drift check opens an issue.

Look at what is on `master` but not on `development`:

```bash
git fetch origin
git log --oneline origin/development..origin/master
python3 scripts/release.py --check-ancestry origin/master origin/development
```

Then pick one:

- **The stray commit should not be on `master`** (the common case — a mistake):
  an admin resets `master` to the last release tag,
  `git push --force-with-lease=master:<stray-sha> origin vX.Y.Z^{commit}:refs/heads/master`
  (needs the ruleset bypass). If the commit's change is wanted, land it on
  `development` through a normal PR.
- **The stray commit must stay** (for example, it was already tagged and
  published): bring it into `development` with a real merge commit — a PR from
  `master` into `development` merged with *Create a merge commit*. If
  `development` is squash-only, an admin temporarily allows merge commits for
  that one PR (or merges with bypass). A squash would not fix the ancestry.

Afterwards `python3 scripts/release.py --check-ancestry origin/master
origin/development` must pass, the drift issue closes itself, and a pending
Release · publish run can be re-run.

## Migration checklist

**Merging the PR that introduced this process switches the release flow.** From
that moment, Release · prepare opens release PRs into `development` and Release ·
publish pushes to `master` and creates tags directly. The old flow (release PR
into `master`, mergeback) keeps working only until then. So the admin
prerequisites below must be in place **before the next release**, and the first
release after the switch should be watched.

Do the steps in order, verifying each:

1. **No release in flight.** No open `release/v*` PR into `master`, no open
   `mergeback/v*` PR, and `python3 scripts/release.py --check-ancestry
   origin/master origin/development` passes. Close any stale release PR into
   `master`; it would not be published any more.
2. **Bypass actor.** Decide which identity Release · publish pushes as. Today
   that is the owner of `RELEASE_TOKEN` via admin bypass; the target is a GitHub
   App (installation token minted in the workflow) or a deploy key with write
   access. Verify: the identity is listed as a bypass actor on the `master`
   ruleset.
3. **`master` ruleset.** Enable *Restrict updates* (keep *Restrict deletions*
   and *Block force pushes*) with the bypass actor from step 2. The `master`
   pull-request rule and its merge-method setting can stay; nothing is merged
   there any more. Verify: as a non-bypass maintainer, `git push origin
   <some-dev-sha>:master` is rejected.
4. **Tag ruleset.** Create a tag ruleset for `refs/tags/v*` restricting
   creation, update and deletion, with the same bypass actor. Verify: as a
   non-bypass maintainer, `git push origin HEAD:refs/tags/v0.0.0-ruleset-test`
   is rejected (if it is not, delete that tag again and fix the ruleset).
5. **Merge the workflow PR** (with *Squash and merge*). Verify on the Actions
   tab that the drift check runs green on the resulting push.
6. **First release, watched.** Run Release · prepare, squash-merge the release
   PR, and follow Release · publish: it should wait for CI on `R`, push `master`
   and the tag in one push, and create the GitHub Release; then check that
   Publish 📦 to PyPI ran and that `git merge-base --is-ancestor origin/master
   origin/development` holds.
7. **Tighten `development`.** Only now restrict `development` to squash merges
   and turn off *Allow auto-merge* if nothing else uses it. The old flow's
   mergeback needed merge commits; once no mergeback can be pending, nothing
   does.
8. **Later:** replace the `RELEASE_TOKEN` owner's admin bypass with the
   dedicated App/deploy key (step 2) and rotate the PAT out.

**Rollback.** Revert the workflow PR on `development` (squash-merged revert PR).
The old workflows then open release PRs into `master` again and need the old
settings: merge commits allowed on `development` (for the mergeback) and on the
`master` pull-request rule, and *Allow auto-merge*. The rulesets from steps 3–4
can stay as long as `RELEASE_TOKEN`'s identity bypasses them — the old flow
pushes the tag with it too — but merging the release PR into `master` then
needs bypass as well, so relax *Restrict updates* when rolling back.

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
