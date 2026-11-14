# Agent quantities principles — the 30 hard gates

This file is the normative statement of what the harness refuses. Each gate is
a Python file under `gates/`, not a paragraph here. If this document and a gate
disagree, the gate is right and this file is stale.

Two design facts sit above all thirty:

**A claim is not a fact.** "Tests passed", "review approved", "done" — an agent
saying so is not evidence. The only evidence is an event in
`.multica/task/execution_trace.jsonl`, written by `tools/trace_writer.py`, with a closed
action set and a system-assigned `seq`. `gates/verdict.py` derives the verdict
from those events. Agents do not grade themselves.

**A gate that is defined and never called is not a gate.** PAS-848/850:
`develop.py`, `ac_satisfaction.py` and `realtime_verify.py` implemented complete
phase gates and the dev prompt never called any of them. G11 and G12 exist so
that cannot happen again.

## Running the gates

```bash
python3 gates/gNN_name.py --workspace .      # exit 0 pass · 1 fail · 2 refused
python3 gates/gNN_name.py --self-test        # built-in fixtures
python3 gates/verdict.py  --workspace . --out .multica/task/verdict.json
python3 gates/finalize.py --workspace .      # --no-gh offline
```

Every gate also supports `--trace <path>` and `--json`. The contract lives in
`gates/_lib.py`; a gate that needs a network, a login, or an LLM is not a gate.

## The ladder

| # | File | Stops | Owners |
|---|---|---|---|
| G1 | `gates/g01_task_type.py` | a run whose declared task_type contradicts its events | all five |
| G2 | `gates/g02_pr_lifecycle.py` | done right after opening a PR, or a merge sha before the merge | orchestrator, dev, dev-debug |
| G3 | `gates/g03_metadata_writeback.py` | delivering work that never reaches the issue record | all five |
| G4 | `gates/g04_checklist_completeness.py` | marking a phase done when it contains no work | orchestrator, dev, dev-debug, test |
| G5 | `gates/g05_loop_breaker.py` | the same operation failing over and over without escalating | orchestrator, dev, dev-debug, test |
| G6 | `gates/g06_ac_completeness.py` | handing over work that covers only part of the acceptance criteria | all five |
| G7 | `gates/g07_verdict_external.py` | an agent grading its own work and calling it a pass | all five |
| G8 | `gates/g08_phase_sequence.py` | entering a phase the previous one never earned | orchestrator, dev, dev-debug, test |
| G9 | `gates/g09_plan_vs_diff.py` | a plan that says one thing and a diff that does another | orchestrator, dev, dev-debug, review |
| G10 | `gates/g10_pr_target.py` | a pull request aimed at main | orchestrator, dev, dev-debug |
| G11 | `gates/g11_no_orphan_gates.py` | a gate defined but never wired into the prompt that should call it | orchestrator |
| G12 | `gates/g12_gates_wired.py` | a gate described in prose but never invoked | all five |
| G13 | `gates/g13_blocked_reason.py` | blocked as a way out rather than a finding | all five |
| G14 | `gates/g14_test_authenticity.py` | a test that cannot fail | all five |
| G15 | `gates/g15_finalize_hard.py` | a close-out any of the five objective checks would refuse | all five |
| G16 | `gates/g16_plan_feasibility.py` | an infeasible plan, or one that files a mode it did not recommend | plan, orchestrator, dev, dev-debug |
| G17 | `gates/g17_ctx_coverage.py` | a run that did work and left nothing the next agent could learn from | plan, dev, dev-debug, test, review, orchestrator |
| G18 | `gates/g18_prod_op_approval.py` | an irreversible production side effect that nobody authorised | orchestrator, dev, dev-debug, finalize |
| G19 | `gates/g19_thirdparty_review.py` | a close-out whose second opinion was never taken, or was waved through | review, dev, dev-debug, orchestrator |
| G20 | `gates/g20_dispatch_mention.py` | a dispatch that named nobody, named someone unreal, or never left | orchestrator |
| G21 | `gates/g21_prompt_budget.py` | a prompt nobody can read and everyone pays for | orchestrator |
| G22 | `gates/g22_contract_wired.py` | a contract nobody checks, or a role nobody declared an interface for | orchestrator |
| G23 | `gates/g23_assignment_dispatched.py` | work that was allocated and never handed to anyone | orchestrator, plan |
| G24 | `gates/g24_finalize_monopoly.py` | a merge or a done written by someone who is not the closer | finalize, orchestrator, dev, dev-debug |
| G25 | `gates/g25_plan_before_work.py` | work that started before anyone planned it | orchestrator, plan |
| G26 | `gates/g26_delivery_shipped.py` | a change that was made and then left in a directory nobody keeps | dev, dev-debug, test, review, finalize |
| G27 | `gates/g27_branch_cleaned.py` | a merged PR whose source branch was left behind | finalize, dev, test, review |
| G28 | `gates/g28_roadmap_advanced.py` | a roadmap that finished a stage and never opened the next one | orchestrator, plan |
| G29 | `gates/g29_plan_description_settled.py` | a plan that committed to a cut while the description was still open | plan, orchestrator |
| G30 | `gates/g30_claims_verifiable.py` | narrating a test, a gate or a file that is not in the tree | orchestrator, dev, dev-debug, test, review, finalize |

`GATE_OWNERS` in each module is the source of truth for the Owners column. G11
reads it and fails when a declared owner's assembled prompt does not cite the
gate.

## G1 — task type matches what you actually did

**拦什么.** A run that declares `task_type=analysis` while emitting
`code_changed`, or `development` while delivering nothing.

**怎么实现.** The type is *inferred* from the events, never read from a field
the agent set: `code_changed`/`pr_created` → `development`; `writeback`/
`handoff_enqueued` → `analysis`; else `unknown`. The inferred type is checked
against the events that type is allowed to have produced.

**对应文件.** `gates/g01_task_type.py` · `gates/verdict.py` (`infer_task_type`,
`MUST_HAVE`) · `tools/trace_writer.py` (`ACTION_SCHEMA`).

## G2 — a PR is not a delivery

**拦什么.** Declaring done immediately after `pr_created`. Writing
`merge_commit_sha` before `pr_merged`. `pr_created` with nothing after it.

**怎么实现.** The merge sha is only legal as data on `pr_merged`; a `pr_created`
event whose URL is never followed by `pr_merged` or `handoff_enqueued` is an
unfinished lifecycle. Phase events that claim completion while a PR is open and
unmerged are refused.

**对应文件.** `gates/g02_pr_lifecycle.py` · `tools/trace_writer.py`
(`pr_created`/`pr_merged` required fields).

## G3 — what a phase produced has to reach the issue

**拦什么.** `pr_created` with no `writeback` carrying that URL. A development
run that closed without writing anything back to the issue record.

**怎么实现.** Every `pr_created` URL must appear in a `writeback`'s field or
value. A development run (code changed or PR opened) with zero `writeback`
events is a failure. `bin/post-comment` dual-writes a `writeback` on a
successful post, so the common path leaves the evidence automatically.

**对应文件.** `gates/g03_metadata_writeback.py` · `bin/post-comment` ·
`gates/finalize.py` (`check_metadata_complete`, H3).

## G4 — a phase is complete when its evidence is complete

**拦什么.** `phase_completed` for a phase that did no work. `plan_drafted` with
no plan artefact. A phase closed by bookkeeping alone.

**怎么实现.** A table of actions that prove a phase did something.
Administrative events do not count — a phase cannot be completed by completing
it. The ladder runs from the lowest entered phase to the frontier, so a skipped
phase does not hide a missing one.

**对应文件.** `gates/g04_checklist_completeness.py`.

## G5 — the third failure is a decision, not a fourth try

**拦什么.** The same operation failing ≥3 times with no `escalate_request`.

**怎么实现.** `retry_attempt` events are grouped by `operation`. A group whose
count reaches 3 and has no matching `escalate_request` is a failure. The gate
fires on the trace, not on the agent's patience.

**对应文件.** `gates/g05_loop_breaker.py` · `tools/trace_writer.py`
(`retry_attempt`, `escalate_request`).

## G6 — a half-finished acceptance set is not a delivery

**拦什么.** A plan declaring N acceptance criteria with fewer than N distinct
evidence points. Handing over partially-covered work as if it were finished.

**怎么实现.** `plan_drafted.ac_count` is the promise. The evidence actions
(`test_run`, `code_compiled`, `review_verdict`, `writeback`, …) are the
delivery. Fewer distinct evidence points than promised criteria is a veto —
unless the run is `blocked_set` with `reason_code=ac_partial_needs_split`, which
is the honest way out.

**对应文件.** `gates/g06_ac_completeness.py`.

## G7 — a verdict is derived, never self-awarded

**拦什么.** A pass verdict with no passing `test_run`. A pass verdict with no
approval. `all_passed` asserted with no test at all.

**怎么实现.** A pass claim is checked against the external facts that would
have to exist for it to be true. `verdict.py` never reads an agent-authored
verdict field; G7 fires when one is asserted without backing events.

**对应文件.** `gates/g07_verdict_external.py` · `gates/verdict.py` (`VETO_GATES`).

## G8 — a phase does not open until the previous one is evidenced

**拦什么.** A later phase appearing while an earlier phase is missing its
required evidence events.

**怎么实现.** `PHASE_REQUIREMENTS` is an ordered ladder: phase → the events
that must exist by the time a later phase appears. `M-1` is exempt — it is
where failures land and it can happen at any time. The check runs from the
lowest entered phase to the frontier, so an empty early phase cannot be passed
over.

**对应文件.** `gates/g08_phase_sequence.py` · `tools/trace_writer.py`
(`ALLOWED_PHASES`).

## G9 — the files you said you would change are the files you changed

**拦什么.** Declared-but-missing (the plan named a file, the diff did not touch
it). Changed-but-undeclared (the diff touched a file the plan never named).

**怎么实现.** `plan_drafted` declares a file list; `code_changed` carries
`files` and `diff_stat`. The two sets are compared and the result is
`clean` or `drift`, with the drift named. Declaring a file you did not need to
change is as much a finding as changing one you did not declare.

**对应文件.** `gates/g09_plan_vs_diff.py`.

## G10 — a PR does not land on main

**拦什么.** `target_branch` in `{main, master}`. A real PR whose base is main
when `gh` is available to check.

**怎么实现.** The declared target is checked against a forbidden set. When `gh`
is reachable the live base is checked too and a mismatch is a failure. Offline
the declared target is the only fact, and the result says so.

**对应文件.** `gates/g10_pr_target.py` · `gates/finalize.py` (`check_pr_status`,
H1).

## G11 — the gate that guards the gates

**拦什么.** A gate module with no `GATE_OWNERS`. An owner whose assembled
prompt never cites its gate. An orphan-allowance whose expiry has passed. A
missing or off-enum `BOUNCE_TARGET`.

**怎么实现.** Each module declares the agents whose prompt must reference it.
Every declared owner is checked, not merely "somewhere in the repo". A genuine
exception goes in `_ALLOWED_ORPHAN_OWNERS` with `issue_id`, `expires_at` and
`reason`; an expired entry is itself a failure, so the backlog is cleared rather
than parked. The same walk checks `BOUNCE_TARGET`: see **Where a failure goes**
below for why a gate that refuses and names nobody is not a gate but a wall.

**对应文件.** `gates/g11_no_orphan_gates.py` (`find_bounce_problems`) ·
`gates/_lib.py` (`iter_gate_modules`, `assemble_prompt`, `BOUNCE_TARGETS`) ·
`prompts/_prefix.core.md` (the shared gate index).

## G12 — naming a gate is not calling it

**拦什么.** A gate referenced only in prose: "we check the diff against the
plan (G9)" and then never runs `gates/g09_plan_vs_diff`.

**怎么实现.** A reference counts as wired only on a command-shaped line: one
carrying `python3`, `bash`, `--workspace`, `--trace` or backticks, or a
checklist item naming the module path. A bare `G9` in a sentence is exactly the
PAS-848 failure in a softer costume.

**对应文件.** `gates/g12_gates_wired.py` · `prompts/_prefix.core.md`.

## G13 — blocked is a finding, not a way out

**拦什么.** An off-whitelist `reason_code`. Evidence shorter than 20 characters.
Evidence with no anchor keyword (`Traceback`, `Error`, `Permission`,
`Connection`, `Timeout`) — i.e. a blocker asserted with nothing behind it.

**怎么实现.** `blocked_set` requires `reason_code` from the whitelist and
`evidence` that carries both length and an anchor. An unsubstantiated block is
refused the same way an unbacked pass is.

**对应文件.** `gates/g13_blocked_reason.py`.

## G14 — a test that cannot fail is not a test

**拦什么.** A test file outside the workspace. A test file with no `assert`. A
test that does not import the module under test. A `test_count` that claims
more cases than the touched test files define. A `test_run` that collected
no tests.

**怎么实现.** AST parse of the test files the trace touched (`code_changed`):
real path inside the workspace, at least one `assert`, an import of the target
module, and `cases_run` **not larger than** the count of `def test_` the
**workspace** defines. The bound is the suite, not the diff: a run may execute
a subset (`pytest tests/unit/test_a.py` out of a touched pair) and it may
execute a superset (`pytest tests/unit/` while the diff touched one file).
Neither is inflation. What is refused is claiming more cases than exist.

Two rules, two owners: **mislabel classification** is the writer's gate
(`tools/trace_writer.py` refuses `test_run` when the command is a static
checker); **empty collection** is this gate's judgment (a `test_run` with
`test_count=0` is refused here). The writer records an honest 0; G14 judges
whether it counts. A test file that merely re-states the self-check the agent
already ran is flagged.

**对应文件.** `gates/g14_test_authenticity.py`.

## G15 — the close-out is mechanical too

**拦什么.** Any of the seven objective checks failing, an AC nobody could
judge, or a close-out that overstates how strong its evidence was.

**怎么实现.** Wraps `gates/finalize.py`, which consults nobody:

| | Check | Refuses |
|---|---|---|
| H1 | `check_pr_status` | target is main · draft · not merged with no handoff |
| H2 | `check_review_verdict` | not **two independent** `review_verdict`s, both approved |
| H3 | `check_metadata_complete` | development work written back to the issue |
| H4 | `check_no_open_blocked` | a `blocked_set` with no `blocked_cleared` |
| H5 | `check_loop_iteration` | more than 3 iteration rounds |
| H6 | `check_kb_writeback_complete` | a `pre_dev`/`parallel` KB todo with no `actual_path` |
| H7 | `check_terminal_intent_consistency` | "no code delivered" claimed while a merge is on the books |

Analysis and operation runs skip H1/H2/H4. They have no MR and never had one,
and running PR gates against them is noise — noise is what trains people to
ignore the output. The task type is inferred from the events, never read from
a field an agent set.

H7 is the anti-wash-trade check, and it is the one that matters most. Closing
on the "no code was ever meant to be delivered" track is legitimate for an
analysis or an operation — it skips review and the AC judgement. The moment a
merge exists, that track is a way around the gates and the two facts cannot
both be true. When several checks fail at once, H7 routes first, because
sending a channel contradiction to `review` with "go look again" answers the
wrong question.

### The honesty declarations

A close-out also states **how hard the evidence is**, and this is derived,
never asserted:

| | When | What it means |
|---|---|---|
| `mode: strict` | the trace shows a plan | a planned delivery |
| `mode: legacy_reconcile` | no plan on record | a direct dispatch, still has to close |
| `verification_level: full` | approved review **and** passing test run | the real thing |
| `verification_level: merge_only` | a merge landed, but one of those is missing | weaker, and it says so |
| `verification_level: description_only` | neither | the weakest, and it says so |

`full` has to be **earned**. Claiming it without both inputs is the thing that
destroys the audit trail, so the tool refuses to produce that claim — an
approved review with no passing test is `merge_only`, not `full`, however much
anyone would like it to be.

### Layer 2: `unclear = reject`

`ac_rollup` turns per-AC judgements into one verdict. Each carries
`{ac_id, verdict: pass|reject|unclear, reason, evidence_ref}`. An AC is a pass
only if the verdict is `pass` **and** `evidence_ref` names something real — a
missing ref, or one pointing at "见上文" / "see above", is the same failure.

**`unclear` is a reject.** This is the last gate before `done`, and the point
of a last gate is not to wave through the things nobody could work out. An AC
that could not be judged either way needs more evidence; it does not need a
pass.

**对应文件.** `gates/g15_finalize_hard.py` · `gates/finalize.py` (`CHECKS`,
`mode_of`, `verification_level`, `ac_rollup`, `first_failure`,
`HARD_GATE_TO_BOUNCE`).

## The trace contract

`tools/trace_writer.py` is the only place execution facts may be written. Four
properties make the trace trustworthy:

1. **Append-only.** Events are added, never rewritten. `O_APPEND`, no update
   path.
2. **Closed action enum.** An unknown action is `exit 2`, not a silent extra.
3. **Schema-validated data.** Each action names its required fields in
   `ACTION_SCHEMA`; a missing field is `exit 2`.
4. **System-assigned `seq`.** The next number is computed from the file.
   `--seq` is accepted and ignored — an agent cannot reorder history.

The path is pinned to `<workspace>/.multica/task/execution_trace.jsonl`. Events carry six
fields: `ts`, `seq`, `phase`, `actor`, `action`, `data`. Actors are a closed set
too — `orchestrator`, `plan`, `dev`, `dev-debug`, `test`, `review`, `finalize`,
`ocr`, `human`. A role that cannot appear in the trace cannot leave
evidence, and a role that cannot leave evidence cannot pass a gate.

This is a different artefact from `bin/ctx`. The trace is per-run evidence and
feeds `verdict.py` / `finalize.py`; the issue context is cross-run memory and
feeds the next agent's handoff. Neither replaces the other.

## The three-layer context

`bin/ctx` is not a log and not a scratchpad. It is three layers with different
writers, different lifetimes and different volume rules, and confusing them is
how a shared memory turns into a wall of text nobody reads.

| Layer | Writer | Shape | Why it is separate |
|---|---|---|---|
| `structured` | `ctx distill` — mechanical, zero LLM | in-place overwrite, one current value per key | Facts the trace already knows. An agent retyping `mr_url` is a second source of truth and a wasted call. |
| `summary` | the agent — judgement | capped: `global` ≤ 100 chars, `per_agent` ≤ 80 | The part a machine cannot derive: what you decided, what you found. G17 fails a run that leaves this empty. |
| `recent_comments` | `ctx recent` — rolling window | ≤ 8 rows, human rows kept longer, ≤ 500 chars each | So a wake reads a few kilobytes instead of the whole comment history. |

Notes under `agents.<name>` roll too (10 per agent, 400 chars each). Every cap
truncates in place and, when it actually lost content, raises
`summary.stale` — a reader must then fall back to the raw comments rather than
trust the distillate. `ctx brief` is the condensed view a wake reads in place
of the comment history.

The cost lever is here, not in prompt bytes. A prompt is a cache prefix and
scales with how many agents load it; a context document is read per wake and
scales with how long the issue has run. Bounding the second is what keeps a
long issue cheap.

## Language is a property of the carrier

Not a preference and not a per-agent choice. Two rules, and they do not
overlap.

**A comment that asks a human to decide or act is written in Chinese.** That
is `bin/post-comment --action blocked` or `--action escalated`, and any message
that stops to ask about direction, permissions, external impact or money. The
person reading it has to judge it.

**Everything else is English.** Prompts, source-code comments, commit
messages, trace events, metadata keys, `contract.yaml` fields, error strings,
agent-to-agent comments.

Why English everywhere else is not a style choice: on equal meaning Chinese
costs **more** tokens, not fewer (o200k +5~12%, cl100k +13~46% — Chinese has
36% of the characters but 94% of the tokens, because BPE compresses CJK
worse). Output tokens are the latency driver, so Chinese also decodes slower.
Longer input degrades reasoning on the same task. Non-English prompts measurably
raise argument-language mismatch and structured-output breakage. And prompts
are cache prefixes, so a Chinese `CLAUDE.md` makes cache write **and** read
more expensive.

Why Chinese is still right for the narrow case: those comments are rare,
capped short by the 结论 rule, and addressed to someone whose own reasoning is
faster in Chinese. The cost lands exactly where it buys something.

`bin/post-comment` enforces this off the `--action` field, so the language is
decided by what the comment *is*, not by what the agent meant. A `blocked` or
`escalated` comment with no Chinese in it is refused.

## Results, not process

A comment is for a peer. Command output is **evidence**, and evidence belongs
in `.multica/task/*.log` and the trace event's `log_path` — the comment is the
conclusion. An agent that pastes its terminal into a comment is not being
thorough; it is making the next reader do the reading it should have done.

The root cause was a contradiction in `_prefix.core.md`: *"Name the command and
paste its output"*. That one line trained every agent to dump its screen. It
now says the opposite, and `bin/post-comment` backs it up.

**Per-role byte caps**, because the legitimate shape of a conclusion is not
the same for every role:

| Role | Cap | Why |
|---|---|---|
| `test` | 600 B | all-green is one sentence; a case table of things that worked is noise |
| `review` | 2000 B | eight findings is a legitimate long conclusion and must not be cut |
| `orchestrator` | 800 B | who and why; not a restatement of the plan |
| `plan` / `dev` / `dev-debug` | 1200 B | what changed, the verifying command, its exit code |

A single global cap would truncate the reviewer and let the test run ramble.

**A body over 400 bytes must lead with its conclusion** — a `## 结论` line or
a first word that is a verdict. This is what `--roots-only --summary --compact`
scans, so a conclusion in paragraph three is a conclusion nobody reads. Below
400 bytes nobody has room to hide anything.

`--note` is exempt from both: a record is not addressed to anyone. `--force`
overrides, and the override is **recorded** as a `comment_gate_override`
writeback — a silent override is how a gate becomes decoration.

**对应文件.** `bin/post-comment` (gate 1c) · `prompts/_prefix.core.md` ·
`agents/*/instructions.md` (each role's output shape).

Three things that are measured to hurt, and are therefore forbidden:

- Telling the model to think in Chinese. Constrain the **output** language if
  you must; the thinking language is the model's to pick, and forcing one costs
  accuracy (a mixed chain beats a forced-English one by 5.6 points on MATH500).
- Writing schemas, JSON keys or identifiers in Chinese. Argument-language
  mismatch is a real failure mode and standard tool-calling metrics do not see
  it.
- Switching to Chinese to save tokens. It is the other way round.

## The orchestration reconcile

`bin/orch-reconcile` is not a gate — nothing scores it — but it is the other
half of the same discipline. Gates decide whether work is good; the reconcile
decides what happens next. Both refuse to take an agent's word for anything.

It is a **stateless scan-decide-act CLI**, run by the orchestrator after every
wake. No scheduling loop: each subcommand scans current state, works out what
is due, does it, exits. State lives in issue metadata, never in process
memory, which is what makes it idempotent and restartable.

| Subcommand | Decides |
| --- | --- |
| `reconcile-mr-merged` | a merge landed → record the sha, dispatch finalize |
| `compute-next-iteration` | dependency topology → the next iteration to wake |
| `maybe-dispatch-finalize` | everything merged → dispatch finalize |
| `stuck-scan` | an in-flight run went quiet → poke it |
| `finalize-stale-scan` | finalize 反复失败 → 幂等升人(G24 兜底) |

Three rules it enforces that are really G1, G2 and G7 wearing different hats:

- **"done" is two facts, never a claim.** An iteration is done when the review
  verdict is approved **and** `merge_commit_sha` is non-empty. Either alone is
  not done. This is G7 applied to the merge rather than to a test run.
- **Finalize alone writes `done`.** `reconcile-mr-merged` records the merge
  and calls finalize; it never closes the issue. This is G1's "only finalize
  writes done" enforced at the point where the old code used to write it.
- **A query failure is an error, never "nothing to do".** The most expensive
  bug this replaces is a lookup that failed and returned an empty set, which
  looks exactly like a clean no-op. Every branch distinguishes the two.

Idempotency is a metadata filter plus an independent latch: the candidate
filter wants `pr_url` set and `merge_commit_sha` empty, and the dispatch latch
records the **sha** it dispatched for — so a branch merged, amended and merged
again dispatches again, while a plain retry does not. The latch goes down only
after the dispatch actually succeeded.

Deferring is fine. Deferring *silently* is not: a hit on the dispatch cap
posts a comment saying so.

## G16 — a plan has to be feasible, and it has to be the plan it recommends

**拦什么.** `delivery_mode` outside the four-value enum · `complete_single_turn`
claimed while the estimate is over 90 minutes · a single-turn plan carrying
more than one iteration · a mode that differs from `recommended_mode` with no
`override_reason` · a missing or non-numeric estimate.

**怎么实现.** Reads `plan_finalized` trace events. The 90-minute budget is a
hard number shared with `agents/plan/instructions.md`; if the two ever
disagree, the planner believes it passed and this gate refuses — change them
together or not at all. A run with no `plan_finalized` passes: not every run
plans, and a gate that fails the absence of work is a gate nobody can use.

**对应文件.** `gates/g16_plan_feasibility.py` · `tools/trace_writer.py`
(`plan_finalized`) · `agents/plan/instructions.md` · `agents/plan/contract.yaml`.

## G17 — a run that did work leaves its judgement behind

**拦什么.** A run that emitted work events (`code_changed`, `test_run`,
`review_verdict`, …) and left no judgement for its own actor — no
`summary.per_agent.<actor>` slot and no note in `agents.<actor>.notes`.

**怎么实现.** The issue context holds two different things. Facts — `mr_url`,
`phase`, `iteration_count` — are derived from the trace by `bin/ctx distill`
and cost nothing to get right. Judgement — what you decided, what you found,
what the next agent needs to know — is not derivable, and it is the reason the
file exists at all. The gate reads the context document and checks that each
working actor left something only it could have written.

The empty section is the tell: `log[]` gets an entry because `post-comment`
writes it for you, and `agents.<name>.notes` stays empty because nobody wrote
it. A log entry proves the run happened; a judgement entry proves something was
understood. An actor with no work events passes — not every run does work, and
a gate that fails the absence of work is a gate nobody can use. A `human`
actor is not judged.

**对应文件.** `gates/g17_ctx_coverage.py` · `bin/ctx` (`summary`, `note`) ·
`prompts/_prefix.worker.md`.

## Where a failure goes

`GATE_STOPS` says what a gate refuses. It does not say what happens next, and
without that a failure is only a wall: the run stops, and then nothing happens,
because nobody was told to pick the work up.

So every gate also declares `BOUNCE_TARGET` — a closed enum, the same one the
roles come from:

| Target | Takes |
|---|---|
| `plan` | an infeasible plan, plan/diff drift, a plan that needs amending |
| `dev` | the code, the diff, the missing write-back, the retarget, an unsubstantiated block |
| `dev-debug` | a real defect found while working, to be root-caused |
| `test` | a test that is missing, fake, or not measuring what it claims |
| `review` | a grade that needs an external eye |
| `orchestrator` | sequencing, lifecycle, loop-breaking, dispatch decisions |
| `finalize` | the close-out is what was refused |
| `human` | the harness itself has to change — agents cannot edit the harness |

`human` is not a failure mode of the design. G11 and G12 are about harness
definitions; an agent cannot fix those, and pretending otherwise is how a run
spins. Naming a person is the honest answer.

A check that knows better than its module default overrides the target per case
by putting `bounce_to` in `GateResult.detail`. G17 does this: which actor left
no judgement is only knowable at check time, so it bounces to that actor rather
than to the module's generic `dev`. An override outside the enum falls back to
the module default — a bounce to a role nobody runs is a bounce into the void.

`gates/finalize.py` carries the same mapping for its hard checks as
`HARD_GATE_TO_BOUNCE`: `H1` → `mr_not_merged`/`orchestrator`, `H2` →
`review_not_approved`/`review`, `H3` → `metadata_missing`/`dev`, `H4` →
`mr_violation`/`dev`, `H5` → `loop_exhausted`/`orchestrator`. Every failure is
computed and kept, but only the **first** failure's routing is handed out —
bouncing to five places at once is not a plan.

G11 fails a gate with no `BOUNCE_TARGET` or one outside the enum. That is what
turns the routing from a comment into a contract.

## The human escape hatch

Mechanised quality constraints have one failure mode the machinery cannot
solve: the gate itself being wrong. Without a way past that, a misjudging gate
deadlocks the whole issue — it fails, and the only fix is editing the harness,
which no agent can do.

So a person can override a gate. On the record, and not easily abused:

**It names who and why.** `bin/gate-bypass set` takes `--by`, `--reason` and
`--evidence` (a comment id or an issue ref) and refuses to write without them.
A silent override is worse than the deadlock it was meant to fix.

**Only a person can write one.** `gate_bypass_set` and `gate_bypass_cleared`
are refused at the write door for any actor but `human`, and
`hooks/guard-command.py` refuses an agent that tries to reach `bin/gate-bypass`
or `prod-approve grant` at all. Both halves matter: the writer stops the
careless, the call-site stops the deliberate. `--gate` takes a hard check's id
(`H3`) or its route name (`metadata_complete`) and folds the two into one
before writing, because `live_bypass` matches the recorded string exactly — a
set under one spelling and a clear under the other used to revoke nothing.
A name the harness does not know is refused rather than recorded.

**It expires.** `--expires-at YYYY-MM-DD` is required and must be in the
future. A bypass with no end date is a permanent hole wearing an escape hatch's
clothes — the same mistake as an orphan allowance with no `expires_at`, and it
is rejected for the same reason.

**It writes both carriers.** The append-only trace (which the gates read) and
the issue metadata `gate_bypass` key (which a person skimming the issue reads).
One command, both. The metadata value is every waiver in force, not just the
one just written — it is an upsert, and a single object made a second waiver
erase the first from the only place a person looks. `--no-metadata` records the
trace alone, for offline use.

**It does not rewrite the verdict.** The gate still reports what it found:
`passed: false`. Alongside it, `effective: pass` and the `bypassed` block say
what to do about it. A runner acts on `effective`; an auditor reads `passed`.
Collapsing the two would erase the fact that the gate disagreed.

```
bin/gate-bypass set  QUANT-11 --gate G3 --reason "comment API down; HUM-2" \
                     --by nachuan --evidence "HUM-2" --expires-at 2026-12-31
bin/gate-bypass clear QUANT-11 --gate G3 --by nachuan
```

The trace actions are `gate_bypass_set` (`gate`, `reason`, `by`, `evidence`,
`expires_at`) and `gate_bypass_cleared` (`gate`, `by`), and only `human` may
emit either. `live_bypass` in `gates/_lib.py` is the single reader: live means
**set by a person**, set for this gate, not cleared since, and not past its
expiry. The actor is checked here as well as at the writer, because a trace is
append-only and the reader cannot assume the writer was this code. A cleared or
expired entry is history, not permission.

`gates/finalize.py` surfaces every override currently in force in its report and
its `live_bypasses` JSON field. **An override nobody sees is a hole.** A hard
check a human overrode is reported as `BYPASS`, is not counted among the
failures to bounce (there is nobody left to bounce to — the person has already
decided), and never turns the close-out green by itself.

A bypass is for a human who has diagnosed the problem. An agent that wants one
has not finished investigating.

## G18 — a production operation ran because a person said it could

**拦什么.** A production operation with no matching human approval · one
approved only after it ran · one approved by an agent · one whose approval has
expired · one approved for a different operation · one whose operation is not
in the closed set at all.

**怎么实现.** G10 keeps a pull request off `main`. It says nothing about the
operations that are worse than a bad merge. Six are enumerated, and the enum is
closed — an operation nobody enumerated is exactly the one that needs asking
about, not the one that slips through:

`backfill` · `prod_ddl` · `prod_merge` · `recalc` · `live_config` ·
`prod_data_write`

Two trace events, and their order is the point:

```
prod_op_approved[operation, by, reason, ticket, expires_at]   # human, first
prod_op_executed[operation, target, exit_code]                # whoever, after
```

Approval is a **precondition**, not an override — which is why it is not
`gate_bypass`. An override lets a *failure* through; an approval lets an
*action* through. An approval written after the fact is a cover-up, not a
permission, and the gate checks the seq order to say which one it was. The
approver must be a `human`: an agent that approves its own production work has
approved nothing. A failed attempt still needs approval — the risk is in the
trying.

`bin/prod-approve` is the door: `grant` records the approval (trace plus the
issue's `archery_approvals` metadata), and `check <op>` is the pre-flight call
the thing that runs the operation makes first. Both read `approval_for` from
G18 itself, so "approved" cannot mean one thing at the door and another in the
audit.

**对应文件.** `gates/g18_prod_op_approval.py` (`approval_for`, `PROD_OPS`) ·
`bin/prod-approve` · `tools/trace_writer.py` (`prod_op_approved`,
`prod_op_executed`) · `prompts/_prefix.core.md` (the stop-and-ask rule).

## G19 — the second opinion happened, and it was really independent

**拦什么.** A close-out with no second `review_verdict` · two verdicts from
one source · a verdict that contradicts its own severity counts · a high or
critical finding closed as `approved` · a security finding closed as
`approved` · an unrecognised verdict string.

**怎么实现.** PAS-848 in one line: a reviewer that can see its own earlier
reasoning will not overturn it. The fix is not a second seat, it is a second
**context**. `ocr` is already a process that reads a diff and starts isolated
sub-agents — it never saw the dev's transcript and never saw the first
reviewer's reasoning. So there is no `second-review` agent and there is not
going to be one; adding a seat would not buy independence, only a handoff.

```
Review (agent, verdict #1)  →  ocr (verdict #2)  →  finalize H2 eats both
```

The severity → verdict mapping is one table, `verdict_for`, and it is the
only rule there is:

| Severity | Verdict |
|---|---|
| `critical`, `high` | `needs_changes` — a real defect, nothing else is honest |
| `medium` | `approved_with_caveats` — real, not a stopper, caveat named |
| `low` | `approved` — advisory, and still counted |

A `security` category finding blocks at **any** severity. On a platform that
moves money, a security note is not a style comment.

The gate recomputes the expected verdict from the counts the report arrived
with and refuses a mismatch: a `needs_changes` report delivered as `approved`
is a finding waved through. The counts travel **in the trace event**, not
only in a file, because a summary field with nothing behind it is the exact
thing this arrangement is meant to catch.

**The division of labour matters.** G19 asks "was there an honest second
opinion"; H2 asks "did both of them approve". A clean-but-honest `needs_changes`
**passes G19** and **fails H2** — that is correct, and collapsing the two
would make a legitimate refusal look like a process failure.

`ocr` runs in its **default** mode. `ocr delegate` hands the review back to a
host agent's own LLM, which puts the judgement back inside the context the
whole arrangement exists to avoid.

ocr is deliberately **low-recall** — it trades missed findings for fewer false
positives. It is therefore a *defect* review, never an *acceptance* review.
"Did this satisfy the ACs" is not its job; `ac_rollup` is what stands behind
it. A clean ocr is not evidence of coverage.

**对应文件.** `gates/g19_thirdparty_review.py` (`verdict_for`, `SEVERITY_*`) ·
`bin/third-party-review` · `gates/finalize.py` (`check_review_verdict`) ·
`tools/trace_writer.py` (`review_verdict`).

## G20 — a dispatch actually left the building

**拦什么.** A `handoff_enqueued` naming no `next_agent` · naming a seat that is
not in the roster · naming `human` or `ocr`, which nobody runs · naming the
actor itself · with no writeback behind it · a fan-out of several targets in
one run.

**怎么实现.** Every other gate looks at a deliverable. This one looks at the
only artefact the orchestration layer produces, because that is where errors
fan out and where the gate coverage was thinnest.

The model-quality argument follows. A small model's characteristic failure is
not bad code, it is **a mention that never fires**: a bare `@Name` posts as
text and wakes nobody, and the chain stops silently. `bin/mention` and
`guard-mention.sh` stop that at post time; this is the backstop at the record
level, and it catches the dispatch that was drafted and never delivered
whatever blocked it.

`next_agent` must be in a closed set of roster seats. A free-text name there
is how a dispatch reaches a roster that does not have that seat — PAS-1289's
same-name-other-squad failure, one step earlier. Several targets in one
handoff is a fan-out, not a delegation: Multica's pending-task dedup is
thread-scoped and will run them in parallel.

**对应文件.** `gates/g20_dispatch_mention.py` · `bin/mention` ·
`bin/post-comment --delegate` · `tools/trace_writer.py` (`handoff_enqueued`).

## G21 — the prompts stay small enough to be read

**拦什么.** A `_prefix.*.md` over 5120 B · an `instructions.md` over 4096 B ·
an assembled prompt over 10240 B.

**怎么实现.** Every agent loads a prompt, and every prompt is a cache prefix:
it is paid for on every request, by every agent that carries it. A prompt that
grows is a tax that compounds, and no review makes a paragraph of prompt look
expensive the way a paragraph of code does.

It matters for the smaller seats too. The orchestrator is the role that reads a
computed next-action and sends one mention — exactly the work a 9B model can
do, and also the role whose prompt gets rewritten most often. A budget is what
keeps "swap in a small model later" from becoming "rewrite the prompt first,
later".

The ceilings are set where the tree is, with headroom that lets a rule be
added and stops one being piled up. A budget that fails the day it lands is a
budget that gets deleted; one with no ceiling at all is not a budget. When one
is over, cut prose, not requirements — the gate index and the closed enums are
load-bearing, the narrative around them is not.

**对应文件.** `gates/g21_prompt_budget.py` · `prompts/_prefix.*.md` ·
`agents/*/instructions.md` · `gates/_lib.assemble_prompt`.

## The contract between roles

Prose says "Dev needs the acceptance criteria" and nobody enforces it, which
is how a task reaches an agent missing the one input that made it actionable
and the run spends its whole budget re-deriving something upstream already
had. So each role declares an interface in `agents/<name>/contract.yaml`, and
`gates/contract.py` checks it at the edges.

```
python3 gates/contract.py --agent dev  --phase pre   # before work starts
python3 gates/contract.py --agent test --phase post  # before handing off
```

| Field | Meaning |
|---|---|
| `inputs_required` | what must exist before the role starts. `pre` that fails emits `escalate_request[reason_code=contract_input_missing]` and exits 1 — **the work does not begin** |
| `produces_required` | what must exist before the role hands off. `post` that fails refuses the handoff |
| `hand_off_to` | the only successors a `handoff_enqueued` may name |
| `any_of` | OR semantics: `at_least` N of the listed alternatives hold |
| `cross_field_constraints` | `when`/`then` — checked only when the premise holds |

`kind` is `trace_event` | `trace_field` | `ctx_field` | `metadata` | `artifact`.

**Sources are dual, on purpose.** Facts live in the trace; judgements live in
the issue context. "Upstream delivered" means both. Checking only the trace
misses judgement-shaped inputs — what a review verdict *meant*; checking only
comments goes back to prose nobody can verify.

G22 is the PAS-848 protection around it: a contract that is written and never
checked is `develop.py` wearing a better costume. It refuses a role with no
contract, a contract missing a required section, a prompt that never calls
`gates/contract.py`, and a `hand_off_to` naming a role that does not exist.
The last of these has a time-boxed allowance for a role designed and not yet
built, so the intent is declared now rather than re-added by hand later — and
the allowance expires, so it has to be resolved.

**对应文件.** `gates/contract.py` (`check_contract`, `satisfied`,
`check_any_of`, `check_constraints`) · `gates/g22_contract_wired.py` ·
`agents/*/contract.yaml` · `scripts/sync-agents.py` (`parse_template`, which
now reads lists of maps).

## G22 — a contract nobody checks is decoration

**拦什么.** A contract that is written and never invoked, or a role with no
declared interface at all.

**怎么实现.** PAS-848/850 shipped three complete phase gates in
`develop.py`, `ac_satisfaction.py` and `realtime_verify.py` and the dev prompt
never called any of them. The agent walked past every one. A contract that is
written and never checked is that same failure in a better costume.

So G22 checks the wiring itself: `gates/contract.py` has to be invoked from
the shared prompt, once, for every role — one place rather than seven copies
of the same instruction. A role whose `contract.yaml` declares no interface is
the other half of the same finding.

**常踩的坑.** Writing the contract is not the work. If nothing calls it, the
interface is a wish.

## G23 — what was allocated got dispatched

**拦什么.** An `assignment` entry with no `agent` · one naming an agent that is
not a roster role · one with no `brief_ref` · a task that was allocated and
never handed off.

**怎么实现.** Plan decides how the work is cut and who does each piece, and
writes both into `assignment`. Orchestrator reads it and sends one mention per
task. That split is the whole point of having a planner: the decision is made
once, in one place, and the dispatch just follows it.

Which creates a new way to fail quietly. If the allocation is written and the
mention never goes out, nothing looks wrong — plan's metadata is complete, the
issue is still `in_progress`, and the chain has simply stopped. A task that is
planned but not dispatched looks exactly like a task in progress.

`brief_ref` is a pointer, not a copy. A task with no brief is a task nobody can
look up, and the comment that carries the brief is the 4KB dispatch this design
exists to refuse.

**对应文件.** `gates/g23_assignment_dispatched.py` · `agents/plan/instructions.md`
(`assignment`) · `tools/trace_writer.py` (`handoff_enqueued`).

## G24 — one role merges, and one role writes done

**拦什么.** A `pr_merged` from an actor that is not `finalize` or `human` · a
`status=done` writeback from an actor that is not `finalize`.

**怎么实现.** The design has said *"Finalize alone writes `done`"* since the
beginning. It was in the orchestrator brief, in the README, and in gate
docstrings, and nothing enforced it: live runs ended with a human merging and a
human flipping the status, because a sentence has no consequence. A monopoly
that is not enforced is not a monopoly.

Why it matters beyond tidiness. The merge is where a change stops being
reversible by a reviewer and starts being the world's problem. The `done` flip
is where the acceptance loop ends and the gates stop running. Both are exactly
the moments a run must not be able to reach by declaring itself finished — the
failure this whole harness exists to refuse.

A human who closes an issue by hand is recorded as `human`, which is honest and
auditable. An agent declaring its own work finished is not.

**对应文件.** `gates/g24_finalize_monopoly.py` · `agents/finalize/instructions.md` ·
`bin/mc status` · `tools/trace_writer.py` (`pr_merged`, `writeback`).

**兜底.** G24 把收口收成 finalize 独占后，引入了一个新失效模式：finalize 若不可达（不在 roster / runtime offline），issue 无声烂在 `in_review`。`bin/orch-reconcile finalize-stale-scan` 是这个缺口的兜底——扫 `finalize_dispatch_attempts >= 3` 的单，幂等升人（同 attempts 值只升一次）。attempts 只计「派不动 finalize」（基础设施不可达），不计「finalize 判不过」（质量门正常 bounce）。

## G25 — nobody works before someone plans

**拦什么.** A `handoff_enqueued` to a worker seat with no `plan_finalized` and
no `assignment` written by `plan` before it.

**怎么实现.** Plan is the first step after an issue lands and it is not
optional. QUANT-18 showed what happens when that is a sentence: Orchestrator
looked at a two-line documentation fix, wrote *"skipping Plan"* in a comment,
and dispatched Dev directly. Nothing failed. G23 passed, because G23 only
checks an allocation that exists — with no allocation on record it reports
"no allocation on record" and moves on. The chain had skipped its first link
and every downstream check was still green.

So the property is stated as an absence, which is the only way to catch it. A
handoff to `plan` or back to `orchestrator` never needs a plan behind it — that
is the first move, not work. The size of the task is not what decides whether
it needs cutting; a one-line fix is still an allocation someone has to make.

**对应文件.** `gates/g25_plan_before_work.py` · `agents/plan/instructions.md` ·
`agents/orchestrator/instructions.md` · `tools/trace_writer.py`
(`plan_finalized`).

## G26 — a change that was made has to land somewhere durable

**拦什么.** A `code_changed` with no `pr_created` behind it · a `pr_created`
carrying no URL · code changed after the PR already merged.

**怎么实现.** QUANT-18 was a two-line documentation correction. Dev edited
`docs/ROADMAP.md`, reported "done" with its verification commands in a comment,
and stopped. The branch was never committed, never pushed, no PR was opened.
Review then read that uncommitted diff and passed it. Every check on the way
out was green, and the only place the change existed was a workdir nobody would
look at again.

A change nobody can retrieve is not a change — it is a claim. This is the claim
the harness was missing: *I did the work*. `pr_created` with a URL is what
turns it into something a person can open.

**对应文件.** `gates/g26_delivery_shipped.py` · `bin/mc` ·
`tools/trace_writer.py` (`code_changed`, `pr_created`, `pr_merged`).

## G27 — the branch a PR came from is gone once the PR is in

**拦什么.** A `pr_merged` whose source branch has no `branch_deleted` · a
`branch_deleted` from an actor that is not `finalize` or `human`.

**怎么实现.** Sixteen merged pull requests on the product repo left sixteen
`agent/*` branches behind. Nothing deleted them: `finalize` ran
`gh pr merge --merge` and stopped. The repo filled with the husks of
delivered work, and after a few weeks nobody could tell a live branch from a
corpse without checking each one's PR by hand.

Deleting is an action with evidence, like merging. `pr_created` already
carries `source_branch`, so there is no ambiguity about which ref is in
question. Order is merge → delete → `pr_merged` → `done`; this gate asks the
simpler question, which is whether anyone cleaned up at all.

`gates/finalize.py`'s H1 does the live cross-check: it fetches `headRefName`
and asks the GitHub API whether the ref still exists. G27 reads the trace;
H1 confirms the ref really disappeared. A human tidying up by hand is
recorded as `human`, which is honest.

**对应文件.** `gates/g27_branch_cleaned.py` · `gates/finalize.py` (`H1`) ·
`agents/finalize/instructions.md` · `tools/trace_writer.py` (`branch_deleted`).

## G28 — a stage that finished opens the next one

**拦什么.** A fully-`done` stage whose successor stage has no sub-issues.

**怎么实现.** QUANT-3 held eleven development sub-issues cut from the
roadmap. They all completed. The roadmap stopped. Nothing looked wrong — the
children were `done`, the parent was `done`, and every check on the way out
was green.

Two facts made it invisible. The children were created without `--stage`, so
they all sat in `unstaged` and the platform's stage barrier never had a wake
point; and nothing anywhere asked "a stage finished — where is the next
one?" The first is fixed at creation time — `bin/mc issue-create` refuses a
child with no `--stage`. This gate is the second.

Stated as an absence, like G25, because that is the only shape that catches
it. A finished stage with no successor is a finding, not a rest state. The
last stage of the roadmap is a legitimate end and is not a gap.

The gate reads a `roadmap_children` snapshot (`{stages, known_stages}`) from
a `writeback`, so the decision is made from recorded facts. With no snapshot
on record it passes honestly — a run that is not driving a roadmap has
nothing to advance, and inventing a gap would bounce every ordinary run.

**对应文件.** `gates/g28_roadmap_advanced.py` · `bin/mc issue-create` ·
`agents/orchestrator/instructions.md` (tracker branch) ·
`tools/trace_writer.py` (`writeback`).

## G29 — plan does not commit to a cut while the description is still open

**拦什么.** A plan commitment — `plan_finalized`, or `plan` writing
`assignment` — whose `description_backfill` is missing or still `pending`.

**怎么实现.** The failure is silent, and it is the one a whole design can
depend on. A human is asked for the missing sections, answers "looks fine",
and never pastes anything. The description sits half-filled, and nothing
downstream can tell "the human chose not to fill it" from "nobody made sure it
was filled". That is an action assumed to happen automatically with no check
that refuses when it does not — the exact shape this harness exists to replace.

So the settlement is a **fact in the trace**, not a feeling in a comment.
`plan` runs `bin/plan-intake`, gets the gaps, asks the human **once**, and
writes `description_backfill` back:

| value | means |
| --- | --- |
| `filled` | every required section is present and no longer scaffolding |
| `declined` | the human answered and chose not to fill them |
| `pending` | the gaps are still open |

Gates read the trace and never the issue body, so this gate checks the record,
not the prose. A human declining is a **settlement**, not a gap — that is why
`declined` passes. What is refused is the absence of any record.

"Commitment" is the same pair G25 accepts as proof that planning happened.
That is not decoration: G25 lets work start on `assignment` alone, so stopping
only the `plan_finalized` path leaves a door open — plan could write the
allocation and never settle the description. Closing both is the whole point.

The description body itself is human-owned and is never rewritten by a tool or
an agent (see `templates/issue-description.md`). This gate does not ask for
that to change; it only insists the outcome is written down.

With no commitment on record it passes honestly: a run that never planned is
G25's refusal, not this one's. A gate must stop its own failure shape and no
other's.

**对应文件.** `gates/g29_plan_description_settled.py` · `bin/plan-intake` ·
`agents/plan/instructions.md` (Reading the description) ·
`tools/trace_writer.py` (`writeback`) ·
`templates/issue-description.md` (write authority).

## G30 — a claim about the tree has to name something in the tree

**拦什么.** Narration that names a test, a gate or a file which is not there.

**怎么实现.** A run narrates what it did: "the 107 tests pass", "`window_keys`
is now the window predicate". Those sentences are read as evidence, and every
other gate checks the work rather than the report of the work.

G30 reads the trace and nothing else — commit messages and `.multica/task/*.json` carry
the same narration and are just as writable, and a gate that trusts the thing
it audits is not a gate. Three classes are checked and nothing else:

| class | must |
| --- | --- |
| file paths | exist on disk |
| test names (`test_*`, two underscores or more) | be discoverable |
| gate names (`gNN_*`) | be a gate module |

Paths are blanked before the symbol scan: `.multica/task/g11_repro_local.log` read as a
bare token is a gate named `g11_repro_local`. Existence only — a test that
exists and passes for the wrong reason is a finding for CI's real run, not for
a scan of prose.

**常踩的坑.** A name that is not there is not automatically a lie. A claim goes
*stale* when a later rewrite deletes the code and leaves the narration — G30
cannot tell that from a fabrication and does not pretend to. The sentence a
human needs is the same either way.

## Adding a gate

1. Write `gates/gNN_name.py` with `GATE_ID`, `GATE_NAME`, `GATE_OWNERS`,
   `GATE_STOPS`, `BOUNCE_TARGET`, `check`, `self_test`.
2. Declare the owners that must call it.
3. Declare where its failures go, from the closed enum.
4. Wire it into the seats that own it: a command-shaped invocation in each
   owner's `instructions.md`, the way the other gates are listed there.
5. Document it here.

Skip (4) and G12 fails. Skip (2) or (3) and G11 fails. That is the point.
