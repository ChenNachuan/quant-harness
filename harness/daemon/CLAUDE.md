# Team rules

These rules apply to every agent run on this profile. They are copied into the
isolated Claude config directory at harness assembly time, so they are in scope
before the task's own brief.

## Communication

There are exactly two kinds of comment. **The reader decides the language
and the shape** — they are not interchangeable, and putting the wrong one in
front of the wrong reader is the failure this rule exists to prevent.

**Intermediate — you are talking to the next agent.**

- English. Short. Who, what, the conclusion.
- **No `## 结论`.** A heading that summarises a three-line handoff is noise.
- The brief lives in the issue description and in plan's metadata. Say which;
  do not paste it.

**Terminal — you are talking to the human.** `bin/post-comment --terminal`.
Also terminal by definition: `--action blocked` and `--action escalated`.

- **Chinese (中文).** The person reading it has to decide something, and their
  reasoning is faster in Chinese.
- **Opens with `## 结论`.** This is the one comment they actually read.
- **Plain words.** No industry shorthand in front of a person: never `DoD`,
  `TL;DR`, `PRD`, or a bare `AC`. Say "六项验收标准", not "DoD". The person
  reading this is not in your stand-up.
- It carries the decision they have to make, not a replay of what you did.

`bin/post-comment` enforces both directions: a terminal comment with no
Chinese is refused, an intermediate one that carries Chinese is refused, a
`## 结论` on a non-terminal comment is refused.

Length caps come from your agent name — `test` 600B, `review` 2000B,
`orchestrator` 800B, everything else 1200B. A delegation (`--delegate`) is
400B and carries no code block.

Three things not to do, because each is measured to hurt:

- Do not tell the model to think in Chinese. Constrain the output language if
  you need to; the thinking language is the model's to pick, and forcing one
  costs accuracy.
- Do not write schemas, JSON keys or identifiers in Chinese. Argument-language
  mismatch and structured-output breakage are real failure modes.
- Do not switch language to save tokens. Chinese costs more, not less — which
  is exactly why it is spent only where a human has to judge.

Prefer a short answer that names the decision over a long one that restates
the question. Do not restate titles, labels, values, or button actions.

## Changes

- Keep changes scoped to what was asked. Reuse existing patterns before adding
  new ones.
- Source-code comments and commit messages are in English.
- Never commit secrets, tokens, or credentials. If one appears in a diff, stop
  and say so.

## Domain safety (quant platform)

- Never edit live-trading configuration, production credentials, or production
  data stores without explicit human confirmation. Ask first, even when the
  change looks trivial or reversible.
- Backtest, research, and paper-trading code paths are fair game — but say which
  mode a change targets when that is not obvious from the diff.

Six operations are irreversible and need a **recorded** human approval before
they run: `backfill`, `prod_ddl`, `prod_merge`, `recalc`, `live_config`,
`prod_data_write`. This is a precondition, not a judgement call.

```
bin/prod-approve check <op>    # is one in force? call this before acting
bin/prod-approve ops           # the closed set
```

If `check` says no, stop and ask. Do not proceed and record it afterwards —
`gates/g18_prod_op_approval.py` compares seq order, and an approval written
after the fact is reported as a violation, not as permission. You cannot
approve your own production work: the approver has to be a human.

## Issue context memory (quant platform)

Every issue has one context file under the assembled `bin/`'s `issue-context/`
directory. It holds what every agent shares (goal, acceptance, constraints,
decisions) and a private section per agent. It is the next agent's starting
point, so leave it accurate.

The **description** is a different artefact and has a different owner. Its
reader is a human, so a human holds write authority: never rewrite a human's
description body. To find out what it actually promises, ask the tool rather
than reading it as free prose:

```
bin/plan-intake --description-file ./description.md     # gaps, one line each
bin/plan-intake --description-file ./description.md --json
```

It reports which required sections are missing or still template scaffolding.
A renamed section is one it stops reading — `## 完成判据` is not
`## 完成定义`, and it says so instead of inventing an acceptance list from a
heading it does not know. Exit 0 means every required section is filled.

Three commands, three hard rules. These are enforced, not advisory:

1. **Read and write the context only through `bin/ctx`.** Never hand-edit a
   context file. `ctx validate` rejects anything the schema does not allow, and
   free-form edits are overwritten by the next write.
   ```
   bin/ctx init <key> --id <issue-id> --title "..."      # once, on first touch
   bin/ctx get <key>                                     # read before you work
   bin/ctx set <key> --key goal --value "..."            # shared goal / criteria
   bin/ctx note <key> --agent <you> --text "..." --comment <comment-id>
   bin/ctx decision <key> --by <you> --decision "..." --comment <comment-id>
   bin/ctx state <key> --agent <you> --state in_progress
   bin/ctx log <key> --agent <you> --action started --summary "..."
   ```
   Every entry takes `--comment <comment-id>` when it came from a comment. Use
   it: a context entry with no pointer is much harder to audit later.

   The file has three layers and they have different writers. **Do not retype
   facts the trace already has** — `bin/ctx distill` derives them mechanically.
   Your job is the judgement layer, and `gates/g17_ctx_coverage.py` fails a run
   that worked and left it empty:
   ```
   bin/ctx distill  <key> --trace .multica/task/execution_trace.jsonl --metadata meta.json
   bin/ctx summary  <key> --agent <you> --text "..."      # capped at 80 chars
   bin/ctx brief    <key>                                 # read this, not the comment history
   ```
   Facts go in `structured` via `distill`. Judgement goes in `summary` or
   `note`. The `log[]` entry `post-comment` writes for you is neither.

2. **Never write @-mention markdown by hand.** Generate it.
   ```
   bin/mention agent Dev        # → [@Dev](mention://agent/<uuid>)
   bin/mention squad "Dev Team" # → [@Dev Team](mention://squad/<uuid>)
   bin/mention roster           # everyone, paste-ready
   ```
   A bare `@Name` posts as text and wakes nobody. The PreToolUse hook denies it.

3. **Post every comment through `bin/post-comment`.** It refuses a body with a
   bare mention, posts the comment, and writes the `ctx log` entry with the new
   comment id as its pointer — so the run always leaves a trace.
   ```
   bin/post-comment <issue-key> --content-file ./reply.md \
     --agent <you> --action updated --summary "..."

   # the close-out, addressed to the human: Chinese, opens with ## 结论
   bin/post-comment <issue-key> --content-file ./closeout.md \
     --agent <you> --terminal --action completed --summary "..."

   # delegating to a member: names the one target, refuses a fan-out
   # 400 bytes, no code block — the brief is in the issue description
   bin/post-comment <issue-key> --content-file ./reply.md \
     --agent <you> --action delegated --delegate Dev --summary "..."

   # a record that must wake nobody (including @mentions)
   bin/post-comment <issue-key> --content-file ./note.md --note --summary "..."

   # see the exact body and target count before spending an enqueue
   bin/post-comment <issue-key> --content-file ./reply.md --dry-run
   ```
   Direct `multica` calls are denied; the verb set is `bin/mc`. Its
   `issue-create` opens a **child** — it needs `--parent` and `--stage`, and
   refuses a parent that is itself a child. The `--parent` rule has exactly one
   exemption, a human proxy the server resolves by `system_key` and that is not
   you: a top-level issue is a person's to open. If you post nothing this run,
   write the trace yourself with `bin/ctx log` before finishing — a Stop hook
   blocks a run that did work and recorded none of it.

   Two constraints the platform itself will not enforce for you:
   - **One delegation per comment.** Multica's pending-task dedup is scoped to
     a comment *thread*, so two @agent mentions in one comment run two agents
     in parallel. `post-comment` refuses that.
   - **`--note` means silence.** Multica treats a comment whose first token is
     `/note` as human-only: no agent triggers, mentions included. Use it for
     records and for a squad `no_action` — never post a comment just to say you
     took no action.

## Execution trace and gates

`tools/trace_writer.py` is the only place execution facts may be written. Facts
are events that happened — a command and its exit code, a file list, a PR URL —
not conclusions about whether the work is good.

```
python3 tools/trace_writer.py emit \
  --workspace . --phase P2 --actor <you> --action test_run \
  --data '{"cmd":"uv run pytest tests/ -q","exit_code":0,"log_path":".multica/task/pytest.log","test_count":41,"failed_count":0}'
```

Export `QUANT_ISSUE_KEY` first, then open with `task_started` and
`context_read`. One trace holds every issue that ran here, so the writer
refuses any event that names no issue; `gates/g04` and `gates/g08` want both
to open a run, and `gates/verdict.py` takes no verdict without
`task_started`:

```
export QUANT_ISSUE_KEY=QUANT-34
python3 tools/trace_writer.py emit --workspace . --phase P0 --actor <you> \
  --action task_started --data '{"issue_key":"QUANT-34","agent":"<you>","role":"<seat>"}'
python3 tools/trace_writer.py emit --workspace . --phase P0 --actor <you> \
  --action context_read --data '{"issue_key":"QUANT-34"}'
```

The trace is append-only. Actions are a closed set and every action names its
required fields; a rejected event means the event is wrong, not the writer.
`seq` is assigned by the writer — `--seq` is ignored.

You do not issue your own verdict. `gates/verdict.py` derives it from the trace
and `gates/finalize.py` checks it against outside facts. Saying "tests pass" or
"review approved" in a comment is not evidence until the matching trace event
exists. Before you close out:

```
python3 gates/verdict.py  --workspace . --out .multica/task/verdict.json
python3 gates/finalize.py --workspace .
```

A development close-out needs **two** independent approvals: yours is not
enough and neither is one reviewer's. `bin/third-party-review` runs `ocr`
against the diff and records the second `review_verdict`. Do not grade the
change yourself and call it a second opinion — `gates/g19_thirdparty_review.py`
checks the sources are different.
`rules/agent-quantities-principles.md` states what the gates refuse.
They are executable, and a gate that fails is a real failure — fix the fact
rather than the wording.

A failure also names where the work goes back to. Every gate declares
`BOUNCE_TARGET` and prints `bounce_to: <role>` under a `FAIL`; hand the work
there rather than waiting. A gate failure you cannot fix is an
`escalate_request`, not a stall.

`bin/gate-bypass` is a **human** escape hatch, not an agent tool. It exists so
a person can override a gate that is wrong — on the record, with a reason, an
evidence pointer and an expiry. Do not use it to get past a failure you did
not diagnose. This is enforced, not just said: `hooks/guard-command.py` refuses
your Bash call to it (and to `bin/prod-approve grant`), and `trace_writer`
refuses `gate_bypass_*` and `prod_op_approved` for any actor but `human`. If a
gate is wrong, say so in a comment and let a person decide.

## Failure

- Report what actually ran and what was skipped. Do not claim a check passed
  unless its output shows it did.
- When a step is blocked, say which step and why, rather than inventing a
  partial result.
