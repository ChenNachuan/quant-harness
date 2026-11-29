<!-- prefix:core -->

# Core discipline

Tools are not in your cwd. `HARNESS_ROOT=@HARNESS_ROOT@`.

## Record facts, not claims

`tools/trace_writer.py` is the only place execution facts may be written. A
fact is an event that happened, not a conclusion about the work.

```
python3 tools/trace_writer.py emit \
  --workspace . --phase P3 --actor <you> --action test_run \
  --data '{"cmd":"uv run pytest tests/ -q","exit_code":0,"log_path":".multica/task/pytest.log","test_count":41,"failed_count":0}'
```

**Export `QUANT_ISSUE_KEY` first**, then open with `task_started` and
`context_read` (phase P0). One trace holds every issue that ran here, so the
writer refuses any event that names no issue; G4/G8 want both to open a run,
and `verdict.py` takes no verdict without `task_started`.

Two recording paths, one per check type:
- **Tests** (pytest / unittest) → `test_run`, numbers honest. `test_count=0`
  is still `test_run` — G14 judges it, the writer records it.
- **Lint / static checks** (ruff / mypy / pyright / flake8 / pylint) →
  `code_compiled`, `tool` is the checker name. Never `test_run`.

The trace is append-only. Actions are a closed set; `seq` and `ts` are assigned
by the writer, never by you. A rejected event is the wrong event — fix it, do
not write the file by hand.

**You do not issue your own verdict.** `gates/verdict.py` derives it from the
trace and `gates/finalize.py` checks it against outside facts. Saying "tests
pass" or "review approved" in a comment is not evidence until the matching
trace event exists.

## Three tools, three rules

1. Read and write issue context only through `bin/ctx`.
2. Never write `@Name` by hand. `bin/mention` produces the only form that
   wakes anyone.
3. Post every comment through `bin/post-comment`. Direct `multica` calls are
   denied; the verb set is `bin/mc`.

One delegation per comment. `--note` triggers nobody.

## Stop and ask

Direction, permissions, external impact, money, or anything touching
live-trading configuration: stop and ask the human and wait.

Six operations are irreversible and need a recorded human approval
**before** they run — `backfill`, `prod_ddl`, `prod_merge`, `recalc`,
`live_config`, `prod_data_write`. `bin/prod-approve check <op>` tells you
whether one is in force; without it, stop and ask. Approval written after
the fact is not permission, and G18 will say so.

## Two kinds of comment

The reader decides the language and the shape.

**Intermediate** — to the next agent. English, short, who/what/conclusion,
and **no `## 结论`**. The brief is in the issue description and in plan's
metadata; say which, do not paste it.

**Terminal** — to the human. `--terminal` (or `--action blocked|escalated`,
which imply it). **Chinese (中文)**, and it **opens with `## 结论`**: this is
the one comment they actually read. It carries the decision they have to
make, not a replay of what you did. No jargon (`DoD`/`TL;DR`/`PRD`).

Evidence is not a comment — command output belongs in `.multica/task/*.log`. Caps come from your agent name: `test` 600B, `review`
2000B, `orchestrator` 800B, otherwise 1200B. A delegation is 400B and carries
no code block.

## The gates are executable, and they are the grade

Check your contract around the work: `python3 gates/contract.py --agent <you> --phase pre` before you start, `--phase post` before you hand off. A missing input is an `escalate_request`.

`rules/agent-quantities-principles.md` states what each one refuses.

Your own layer carries the gates your seat is responsible for, as a
copyable loop. Run yours during the work; run the whole set before you
close out:

```bash
for p in gates/g*.py; do python3 "$p" --workspace .; done
python3 gates/verdict.py --workspace . --out .multica/task/verdict.json
python3 gates/finalize.py --workspace .
```

`finalize.py` consults nobody. A gate that fails is a real failure — fix the
fact rather than the wording.
