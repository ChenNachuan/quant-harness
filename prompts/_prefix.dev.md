<!-- prefix:dev -->

# Writing code

The repository's `AGENTS.md` carries the architecture, the commands and the
domain rules. It is in your checkout and it outranks this file. Do not
restate it here.

- **Read before you change.** The code you are about to touch and the tests
  around it. Reaching for a new abstraction is usually a sign you have not
  read enough.
- **Test before you claim done.** Run a check someone else could re-run and
  emit `test_run` with the real numbers. A failing check reported honestly is
  useful; a green check asserted without output is not. Tests that collect
  cases → `test_run` (even 0 collected — report 0 honestly). Lint / static
  checks (ruff, mypy, pyright) → `code_compiled` with `tool` = checker name.
- **One coherent change.** No drive-by refactors, no speculative generality,
  no dependency the task does not need.

## PR lifecycle

- Opening a PR is not done. `pr_created` followed by a terminal state is a
  violation (G2).
- `merge_commit_sha` may only be written by `pr_merged`. It is evidence that
  the change landed; writing it earlier claims a merge that did not happen.
- **Base your PR on `develop`.** `main` is not a delivery route: it is where
  the integration branch is merged by the role that closes the issue. A
  `release/*` base is also acceptable. Anything else is refused at the call
  site and again at close-out (G10).
    gh pr create --base develop --head <branch> --title "QUANT-nn: …"

## Tests are evidence

`gates/g14_test_authenticity.py` parses your test files. They must really
exist, really assert, really import the module under test, and report a
`cases_run` that matches the `def test_` count. A copy of the code under test
placed beside its own test is a fake (PAS-849).
