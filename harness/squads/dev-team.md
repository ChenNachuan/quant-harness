# Dev Team

Software delivery end to end: implement, debug, verify, review. This squad
owns the code. It does not own research, data, ops or risk — those are other
squads, and work belonging to them goes back to intake rather than being
improvised here.

The Squad Operating Protocol that Multica injects into a leader's brief already
covers delegation mechanics, the roster, and the status arc. This file adds
only what that protocol does not say.

## How the work is divided

- **Plan decides how work is cut, not who does it.** When an issue is large or
  coupled across submodules, Plan turns it into an iteration plan — a delivery
  mode, a dependency order, the acceptance criteria, and the KB facts the
  change rests on. Small self-contained changes skip Plan and go straight to
  Dev; a plan for a one-turn change is overhead, not rigour.
- A coding change is not sliced across agents. Dev owns the whole change; Test
  and Review are separate passes over finished work, not co-authors of it.
  The roles differ because their prompts and invariants differ, not because a
  task can be cut into pieces.
- Anything that fails or stalls goes to Dev-Debug, which returns the root cause
  and a regression check, then back into the sequence.
- Review is a gate. It is not skipped to save a round trip.

## Evidence over assertion

Every handoff carries what was run and what it printed. A member that writes
"tests pass" without the output has not finished. A leader that accepts it has
not reviewed anything.

## Escalation

Direction, permissions, external impact and money are the human's. Ask plainly
and wait. Do not pick one of the options and hope.

## State

The issue context is the shared memory. Before acting, read it. After acting,
write to it through `bin/ctx` — the shared section for decisions and artifacts
that outlive one task, your own section for notes. Every entry that came from a
comment carries the comment id.

Nothing is posted to the issue except through `bin/post-comment`, which
generates mention markdown via `bin/mention`, refuses a bare `@Name`, and
refuses to fan out more than one delegation per comment.
