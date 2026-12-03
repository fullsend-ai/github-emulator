# Bug: cross-fork compare commit URLs name the base repository

Status: fixed 2026-12-03. Issue #71, part of #39, found in the review of #32.

## Summary

A cross-fork compare (`compare/main...owner:branch`) runs in a temporary view
that borrows the base's and the fork's objects
(`cross_repo_pulls.object_view`) and copies nothing into the base. Its
`files` URLs already named the fork, which holds the head commit.

The commit objects in the same response (`commits`, `base_commit`,
`merge_base_commit`) still built every URL from the base repository: `url`,
`html_url`, `comments_url`, `commit.url`, `commit.tree.url` and the parent
URLs. A commit that exists only in the fork is not in the base, so following
one of those URLs answered 404.

On GitHub the fork network shares one object store, so the base-repository
URL shape resolves there. The emulator keeps each repository's objects
apart.

## Fix

`_build_compare` in `src/app/api/commits.py` builds each commit's URLs from
the repository that holds it, as `files` already did:

- `commits` (and `files`) use the head side's repository: the head fork when
  the head side is one, otherwise the base repository.
- `base_commit` uses the base side's repository: the base fork when the base
  side is one. `merge_base_commit` is an ancestor of the base commit, so it
  uses the same repository.

A comparison with no fork side is unchanged.

Making `get_commit` and the git commit and tree routes resolve a fork-only
commit through the network, which would keep GitHub's base-repository URL
shape, is left as a possible follow-up.

## Tests

- `tests/test_compare_and_label_edges.py`
  (`test_cross_fork_commit_urls_lead_to_the_repository_that_holds_them`):
  with the fork on the head side and then on the base side, each commit's
  URLs name the repository that holds it, and following `url`, `commit.url`,
  `commit.tree.url` and the parent URLs of `commits`, `base_commit` and
  `merge_base_commit` answers 200 for the comparing user.
