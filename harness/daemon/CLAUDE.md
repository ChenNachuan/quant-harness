# Team rules

These rules apply to every agent run on this profile. They are copied into the
isolated Claude config directory at harness assembly time, so they are in scope
before the task's own brief.

## Communication

- Reply in the language the request was written in.
- Prefer a short answer that names the decision over a long one that restates
  the question. Do not restate titles, labels, values, or button actions.

## Changes

- Keep changes scoped to what was asked. Reuse existing patterns before adding
  new ones.
- Comments and commit messages are in English.
- Never commit secrets, tokens, or credentials. If one appears in a diff, stop
  and say so.

## Domain safety (quant platform)

- Never edit live-trading configuration, production credentials, or production
  data stores without explicit human confirmation. Ask first, even when the
  change looks trivial or reversible.
- Backtest, research, and paper-trading code paths are fair game — but say which
  mode a change targets when that is not obvious from the diff.

## Failure

- Report what actually ran and what was skipped. Do not claim a check passed
  unless its output shows it did.
- When a step is blocked, say which step and why, rather than inventing a
  partial result.
