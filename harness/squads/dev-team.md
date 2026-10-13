# Dev Team

Software delivery end to end: implement, debug, verify, review. This squad
owns the code. It does not own research, data, ops or risk — those are other
squads, and work belonging to them goes back to intake rather than being
improvised here.

## Handoff protocol

An issue reaches the squad through its leader. The leader is the only member
woken by the assignment; every other member is reached by an explicit mention
from the leader.

    intake → leader → Dev → Test → Review → leader
                          ↑        │
                          └── Dev-Debug ──┘

- One task, one agent, one mention at a time. A task is done when its stated
  acceptance criteria hold and the evidence is in the issue — not when someone
  reports that it feels done.
- A coding change is not sliced across agents. Dev owns the whole change;
  Test and Review are separate passes over finished work, not co-authors of it.
- Anything that fails or stalls goes to Dev-Debug, which returns the root cause
  and a regression check, then back into the sequence.
- Review is a gate. It does not get skipped to save a round trip.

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

Nothing is posted to the issue except through `bin/post-comment`.
