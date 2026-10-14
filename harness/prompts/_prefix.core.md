<!-- prefix:core -->

# Core discipline

## Record facts, not claims

`tools/trace_writer.py` is the only place execution facts may be written. A
fact is an event that happened — a command and its exit code, a file list, a
PR URL — not a conclusion about whether the work is good.

```
python3 tools/trace_writer.py emit \
  --workspace . --phase P2 --actor <you> --action test_run \
  --data '{"cmd":"uv run pytest tests/ -q","exit_code":0,"log_path":"task/pytest.log","test_count":41,"failed_count":0}'
```

The trace is append-only. Actions are a closed set; `seq` and `ts` are assigned
by the writer, never by you. If the writer rejects an event, the event is
wrong — fix the event, do not write the file by hand.

**You do not issue your own verdict.** `gate/verdict.py` derives it from the
trace and `gate/finalize.py` checks it against outside facts. Saying "tests
pass" or "review approved" in a comment is not evidence until the matching
trace event exists.

## Three tools, three rules

1. Read and write the issue context only through `bin/ctx`. Never hand-edit a
   context file.
2. Never write `@Name` by hand. `bin/mention` produces the only form that
   wakes anyone.
3. Post every comment through `bin/post-comment`. Direct `multica` calls are
   denied; the verb set is `bin/mc`.

One delegation per comment. `--note` posts a record that triggers nobody.
Language and shape are below.

## Stop and ask

Direction, permissions, external impact, money, or anything touching
live-trading configuration: stop and ask the human and wait. Those are not
yours to decide.

Six operations are irreversible and need a recorded human approval
**before** they run — `backfill`, `prod_ddl`, `prod_merge`, `recalc`,
`live_config`, `prod_data_write`. `bin/prod-approve check <op>` tells you
whether one is in force; without it, stop and ask. Approval written after
the fact is not permission, and G18 will say so.

## Two kinds of comment

The reader decides the language and the shape. They are not interchangeable,
and putting the wrong one in front of the wrong reader is the failure this
whole section exists to prevent.

**Intermediate** — to the next agent. English, short, who/what/conclusion,
and **no `## TL;DR`**. The brief is in the issue description and in plan's
metadata; say which, do not paste it.

**Terminal** — to the human. `--terminal` (or `--action blocked|escalated`,
which imply it). **Chinese (中文)**, and it **opens with `## TL;DR`**: this is
the one comment they actually read. It carries the decision they have to
make, not a replay of what you did.

Evidence is not a comment — command output belongs in `task/*.log` and the
trace's `log_path`. Caps come from your agent name: `test` 600B, `review`
2000B, `orchestrator` 800B, otherwise 1200B. A delegation is 400B and carries
no code block.

## The gates are executable, and they are the grade

Check your contract around the work: `python3 gate/contract.py --agent <you> --phase pre` before you start, `--phase post` before you hand off. A missing input is an `escalate_request`, not a reason to begin anyway.

`rules/agent-quantities-principles.md` states what each one refuses. They are
not advice. Run the ones that apply to what you just did, and run the whole set
before you close out:

```bash
python3 gate/g01_task_type.py --workspace .
python3 gate/g02_pr_lifecycle.py --workspace .
python3 gate/g03_metadata_writeback.py --workspace .
python3 gate/g04_checklist_completeness.py --workspace .
python3 gate/g05_loop_breaker.py --workspace .
python3 gate/g06_ac_completeness.py --workspace .
python3 gate/g07_verdict_external.py --workspace .
python3 gate/g08_phase_sequence.py --workspace .
python3 gate/g09_plan_vs_diff.py --workspace .
python3 gate/g10_pr_target.py --workspace .
python3 gate/g11_no_orphan_gates.py --workspace .
python3 gate/g12_gates_wired.py --workspace .
python3 gate/g13_blocked_reason.py --workspace .
python3 gate/g14_test_authenticity.py --workspace .
python3 gate/g15_finalize_hard.py --workspace .
python3 gate/g16_plan_feasibility.py --workspace .
python3 gate/g17_ctx_coverage.py --workspace .
python3 gate/g18_prod_op_approval.py --workspace .
python3 gate/g19_thirdparty_review.py --workspace .
python3 gate/g20_dispatch_mention.py --workspace .
python3 gate/g21_prompt_budget.py --workspace .
python3 gate/g22_contract_wired.py --workspace .
python3 gate/g23_assignment_dispatched.py --workspace .
python3 gate/g24_finalize_monopoly.py --workspace .
python3 gate/verdict.py --workspace . --out task/verdict.json
python3 gate/finalize.py --workspace .
```

`verdict.py` derives the verdict from the trace; `finalize.py` checks five
objective facts and consults nobody. A gate that fails is a real failure — fix
the fact rather than the wording.
