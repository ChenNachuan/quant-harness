# Quant Platform Harness

The team harness for the quant trading platform. A harness is a git repository
that turns a bare agent runtime into an execution unit carrying the team's
skills, plugins, knowledge, and behavior rules. The Multica daemon clones it,
runs its fixed entrypoint, and points agent runs at the assembled output.

**Current scope: the assembly layer only.** `_COMPONENTS` is empty on purpose —
the skeleton is here and verified; capabilities get added as component repos
exist. `agents/`, `squads/`, `skills/`, and `gates/` are later phases and are
not in this tree yet.

## Layout

```text
harness/
  setup.sh                  fixed entrypoint — the daemon calls this by path
  daemon/
    daemon-harness.sh       assembles _COMPONENTS into the workspaces root
    CLAUDE.md               global rules injected into the isolated config dir
    settings.json           copied beside CLAUDE.md (see note below)
    env                     team env exports (convention for your own wrappers)
    _COMPONENTS             component rows — currently header only
    _COMPONENTS.example     format sample
  agents/<name>/            agent shape + instructions        (later phase)
  squads/<name>.yaml        agent groupings                   (later phase)
  skills/<name>/SKILL.md    team skills                       (later phase)
scripts/
  claude-wrapper.sh         portable reference; Multica does not use it
```

The daemon runs `<clone-root>/harness/setup.sh`, so the repository root holds a
`harness/` directory. Keep that path lowercase — Linux clones are
case-sensitive.

`settings.json` is not in the upstream Multica template. This harness copies it
into `claude-config/` alongside `CLAUDE.md`, because the daemon points
`CLAUDE_CONFIG_DIR` at that directory and Claude reads both from there. It
currently sets `includeCoAuthoredBy: false` only.

## The contract

The daemon prepares a checkout under
`<WorkspacesRoot>/harness-src/versions/<sha>/`, then executes
`harness/setup.sh` with:

| Variable | Value |
| --- | --- |
| `MULTICA_WORKSPACE_DIR` | the profile workspaces root; assembly output goes here |
| `MULTICA_HARNESS_REPO` | the harness repo URL |
| `MULTICA_HARNESS_REF` | the ref being prepared (default `feature`) |
| `MULTICA_HARNESS_DIR` | this checkout's root |

Configure the daemon with three knobs (env vars or `multica config set`):

| Knob | Env | Default |
| --- | --- | --- |
| harness repo | `MULTICA_HARNESS_REPO` | (unset = disabled) |
| harness ref | `MULTICA_HARNESS_REF` | `feature` |
| setup interpreter | `MULTICA_HARNESS_RUNNER` | `bash` |

This harness uses branch `main`, so set the ref explicitly everywhere — the
default `feature` will not resolve.

## Component rows

`_COMPONENTS` holds one row per team component:

```text
name|repo|ref|plugin-subpath|build-cmd
```

A `-` field means empty. `build-cmd` is the remainder after the fourth
separator, so it may itself contain `|`. A row whose `plugin-subpath` names an
existing directory contributes that directory to `plugins.conf`, which the
daemon forwards to Claude as `--plugin-dir`.

Each row is assembled under `<WorkspacesRoot>/harness/` (distinct from the
harness-repo tree at `<WorkspacesRoot>/harness-src/`):

```text
harness/
  <name> -> .versions/<name>/<sha>/    the live symlink
  .versions/<name>/<sha>/              one shallow clone per resolved commit
```

The script resolves `<sha>` with `git ls-remote` (first field of the first data
line, same rule as the daemon's own harness sync), then:

- **already assembled at that SHA** — skip clone and build entirely; only the
  live symlink is re-asserted. This is the idempotent no-op path.
- **new SHA** — shallow clone into `.versions/<name>/<sha>/`, run `build-cmd`
  only on that fresh checkout, then switch the symlink atomically.

Old version directories are kept for rollback, but not forever: after each
assembly pass the script keeps the live target plus the 3 most recent others
per component by directory mtime and deletes the rest. `keep_versions` at the
top of `daemon-harness.sh` sets that number; the live target and in-progress
`*.tmp` clones are never removed. Expect at most `keep_versions + 1` directories
per component.

A failed build removes the version directory it just created, so "directory
exists" always means "fully assembled" and the next sync retries. Assembly must
stay **idempotent** (re-running is a no-op) and **additive** (one failing
component is a warning, not a fatal error). The `daemon-harness.sh` here already
behaves that way; keep it that way when you extend it.

## What the daemon does with the output

| Output | Consumed as |
| --- | --- |
| `<WorkspacesRoot>/plugins.conf` | `--plugin-dir` entries on Claude launches; paths point through `harness/<name>/<plugin-subpath>` so a SHA switch is picked up without rewriting the file |
| `<WorkspacesRoot>/harness-components.json` | per-component assembly results, folded into `harness-status.json`'s `components` field and onto the server |
| `<WorkspacesRoot>/claude-config/` | `CLAUDE_CONFIG_DIR` for Claude launches (isolated from `~/.claude`) |
| `<WorkspacesRoot>/harness/<name>` | the live component symlink (`-> .versions/<name>/<sha>/`) |
| `harness-src/current` | the active harness-repo checkout symlink; switched only while the daemon is idle |

Prepare always runs (it is additive). The `current` symlink is switched only
when no task is running, so a sync never interrupts a live run.

## Claude plugin injection

Multica injects `--plugin-dir` on the Go side (`buildClaudeArgs` in
`server/pkg/agent/claude.go`). `scripts/claude-wrapper.sh` is a portable
reference for launching Claude outside Multica; it is deliberately not on the
Multica path so there is exactly one injection mechanism.

## Local bring-up

Point a daemon at this repo on disk before pushing anything. The daemon accepts
a `file://` URL, so the whole path is offline.

```bash
# 1. One-time assembly smoke, no daemon involved
WS=~/multica_workspaces_harness-smoke && rm -rf "$WS" && mkdir -p "$WS"
MULTICA_WORKSPACE_DIR="$WS" \
MULTICA_HARNESS_REPO="file:///Users/nachuan/Documents/harness" \
MULTICA_HARNESS_REF="main" \
MULTICA_HARNESS_DIR="$HOME/Documents/harness" \
bash ~/Documents/harness/harness/setup.sh

# 2. Point a daemon at it and start it in the foreground
#    Use a throwaway profile so the running daemons are untouched.
MULTICA_HARNESS_REPO="file:///Users/nachuan/Documents/harness" \
MULTICA_HARNESS_REF="main" \
multica --profile harness-bringup daemon start --foreground
```

`file://` needs three slashes and an absolute path. The ref is set explicitly
here because the daemon default is `feature`, not `main`. The daemon clones the
repo rather than reading the working tree, so a commit has to exist first.

The first sync runs about **20 seconds** after the daemon starts, then repeats
every **30 minutes**. There is no force-sync command: after editing this repo,
restart the daemon or wait for the next tick.

### Verification

With `<root>` standing for the workspaces root (`MULTICA_WORKSPACES_ROOT`,
default `~/multica_workspaces`):

```bash
# 1. Sync status — expect sync_status "ok" and the resolved commit
cat <root>/harness-status.json

# 2. Plugin directories — one path per component, through the component symlink
cat <root>/plugins.conf

# 3. Component links — one relative symlink per assembled component
ls -la <root>/harness/

# 4. Injected team rules
cat <root>/claude-config/CLAUDE.md

# 5. The daemon's report, as the server stores it
multica runtime list

# 6. Per-component results
cat <root>/harness-components.json
```

Expected shapes:

| # | Check | Healthy output |
| --- | --- | --- |
| 1 | `harness-status.json` | `{"sync_status":"ok","current_commit":"<sha>","repo":"...","ref":"main","components":[...]}` |
| 2 | `plugins.conf` | `# Generated by harness setup...` then `<root>/harness/<name>/<plugin-subpath>` per component |
| 3 | `harness/` | `<name> -> .versions/<name>/<sha>/` |
| 4 | `claude-config/CLAUDE.md` | the `harness/daemon/CLAUDE.md` you shipped |
| 5 | `multica runtime list` | the `HARNESS` column shows `ok` |
| 6 | `harness-components.json` | one object per `_COMPONENTS` row: `{"name","sync_status","sha"?, "plugin"?, "error"?}` |

With `_COMPONENTS` empty, checks 2, 3 and 6 are healthy when they show no
component entries at all: `plugins.conf` is the header line with no paths,
`harness/` holds no symlinks, and `harness-components.json` is `[]`.

Check 3 is the component tree the assembly script builds. The harness repo's
own checkouts live separately under `<root>/harness-src/versions/<sha>/` with a
`current` symlink that only moves while the daemon is idle.

`sync_status` values beyond `ok` are `degraded` (the `error` field says what
broke), `preparing` (clone or setup still running), and `disabled` (no
`MULTICA_HARNESS_REPO` configured).

### Troubleshooting

| Symptom | What to check |
| --- | --- |
| `sync_status` is `disabled` | `MULTICA_HARNESS_REPO` is unset for this profile. `multica config show` lists the resolved knobs. |
| `sync_status` is `degraded` | Read `error` in `harness-status.json`. `cannot resolve` means the component repo or ref is wrong; `clone failed` is usually a URL or auth problem; `setup failed` prints the script's own output. |
| `sync_status` is `preparing` | Still working, or `harness/setup.sh` is slow. First sync includes a clone. |
| `plugins.conf` has no entries | Every `_COMPONENTS` row warned and skipped. Run the daemon in the foreground and read the `[harness] warn:` lines — each names the row and the reason. With no rows at all this is expected. |
| Which component failed, and why | `cat <root>/harness-components.json` — one row per `_COMPONENTS` entry with its `sync_status`, `sha`, and `error`. This is the machine-readable form of the `[harness] warn:` lines. |
| `harness/` has no component links | `_COMPONENTS` is missing from the harness repo, or every row failed before the link step. |
| A component link points at an old SHA | The new SHA's build failed and its version directory was removed for retry; the link intentionally keeps the last good one. The warn line names it. |
| `HARNESS` column shows `-` | The daemon has not reported yet (give it the first 20s), or it is running a build too old to report harness status. |
| `CLAUDE.md` is missing under `claude-config/` | The harness repo has no `harness/daemon/CLAUDE.md`, so nothing is copied. Not an error. |

Component plugins are read at Claude launch. A live run keeps the plugin
directories it started with; a SHA switch takes effect on the next task.

---

## Harness — project structure

```
harness/
├── setup.sh                      # entrypoint the daemon runs by exact path
├── daemon/
│   ├── daemon-harness.sh         # assembly: clones, copies, materialises config
│   ├── _COMPONENTS(.example)     # name|repo|ref|plugin-subpath|build-cmd
│   ├── CLAUDE.md                 # team rules, copied to claude-config/
│   ├── settings.json             # hook wiring; @HOOKS_DIR@ substituted at assembly
│   └── env                       # convention for wrappers; copied to harness-env.sh
├── agents/<name>/
│   ├── agent.yaml                # name, description, multica server_name/squad/role,
│   │                             #   AGENT_PREFIX_TIERS, skills
│   └── instructions.md           # the agent's own prompt (appended after the prefixes)
├── squads/
│   ├── dev-team.yaml             # leader + members + roles
│   └── dev-team.md               # how the squad divides work
├── prompts/
│   ├── _prefix.core.md           # tier 1: evidence discipline, three tool rules
│   ├── _prefix.worker.md         # tier 2: one task, evidence, own ctx section
│   └── _prefix.dev.md            # tier 3: coding role, PR lifecycle, test authenticity
├── bin/
│   ├── ctx  ->  ctx.py           # issue-context memory (no multica calls)
│   ├── mention  ->  mention.py   # mention markdown + bare-@ gate
│   └── post-comment              # the only sanctioned comment path
├── hooks/
│   ├── guard-mention.sh          # PreToolUse/Bash: denies direct comment writes
│   └── require-context.sh        # Stop: blocks a run that recorded nothing
├── schemas/
│   └── issue-context.schema.json # the shape bin/ctx enforces
├── tools/
│   └── trace_writer.py           # sole write path for execution_trace.jsonl
├── gate/
│   ├── _lib.py                   # GateResult / Case / trace access / CLI contract
│   ├── g01_task_type.py … g15_finalize_hard.py
│   ├── verdict.py                # derives a verdict from the trace
│   └── finalize.py               # five objective checks, consults nobody
└── rules/
    └── agent-quantities-principles.md   # G1–G15, normative

scripts/
├── sync-agents.py                # harness templates -> live Multica records
├── verify.sh                     # the contract CI enforces (15 sections)
└── claude-wrapper.sh             # portable reference launch; not on the Multica path
```

`harness/agents/` and `harness/squads/` are **templates**. Multica does not read
them; `scripts/sync-agents.py` pushes the assembled prompt to the live records.

## What is implemented today

**1. Assembly (`setup.sh` → `daemon-harness.sh`).** Reads `_COMPONENTS`, does a
shallow clone per resolved commit into `.versions/<name>/<sha>/`, points a live
symlink at it, keeps the newest 3 plus the live one. Copies `bin/ hooks/ schemas/
prompts/ tools/ gate/ rules/` into the workspaces root (copied, not symlinked —
a harness update must not pull the rug out from under a mid-flight run), drops
`__pycache__`, and writes `plugins.conf`, `harness-components.json`,
`quant-context.env` and `claude-config/{CLAUDE.md,settings.json}`. Writes are
atomic (`atomic_write`), the whole thing is idempotent and additive.

**2. Issue-context memory (`bin/ctx`).** One JSON document per issue under
`issue-context/<key>.json`, validated against `schemas/issue-context.schema.json`.
Shape: `issue` identity, `shared` (goal / acceptance / constraints / decisions /
artifacts), a private `agents.<name>` section per agent, and a `log[]`. Every
traceable entry carries a `comment` pointer; log entries also carry `task_id`.
Writes go through `mktemp` + `os.replace` under `fcntl.flock`, so concurrent
writers never tear the file. Subcommands: `init get set note decision artifact
state log validate has-log path dir`. `index.json` and `roster.json` are
reserved tool state and excluded from `validate`.

**3. Mention gate (`bin/mention` + `guard-mention.sh`).** A bare `@Name` posts as
text and wakes nobody; the only working form is
`[@Name](mention://agent/<uuid>)`. `bin/mention` generates it and `check` /
`targets` inspect a body. The PreToolUse hook denies direct
`multica issue comment add|update` and re-checks any `post-comment` body for
bare mentions. The stdin read is bounded (a hook that hangs with
`onFailure:"block"` would deny every Bash call), and every verdict is appended
to `.hook-trace.log` so a hook that allowed is distinguishable from one that
never ran.

**4. Comment path (`bin/post-comment`).** The single route to a comment. Before
posting it refuses: a bare mention; more than one agent/squad mention (Multica's
pending-task dedup is thread-scoped, so two mentions in one comment run two
agents in parallel); a `--delegate` that does not match the body's single
mention; a `--delegate` onto a target already `in_progress` (unless `--force`).
`--note` prepends `/note`, which Multica treats as human-only — no triggers,
mentions included. After posting it writes the `ctx log` entry carrying the new
comment id, and dual-writes a `writeback` trace event (a comment reaching the
issue and leaving the evidence the gates read are one action). `--dry-run` shows
the body and target count without spending an enqueue. Every gate runs offline;
`multica` is resolved only at the moment a comment is actually posted.

**5. Stop gate (`hooks/require-context.sh`).** A Multica issue run cannot end
without a `ctx log` entry for its `task_id`. Blocks with the exact command to
run; `MAX_BLOCKS=5` circuit-breaks so a wedged run cannot loop forever; internal
errors fail open.

**6. Prompt tiers.** Each agent declares `AGENT_PREFIX_TIERS` as an ordered
list. The prompt Multica receives is `_prefix.core.md` + `_prefix.worker.md` +
`_prefix.dev.md` (as declared) + `agents/<name>/instructions.md`. Today:
orchestrator `[core]`; test / review `[core, worker]`; dev / dev-debug
`[core, worker, dev]`. Assembled prompts are 5.3–7.1 KB. One edit to a prefix
reaches every agent that loads it, and `sync-agents.py --check-only` asserts the
concatenation begins with the first prefix and ends with the agent's own body.

**7. Execution trace (`tools/trace_writer.py`).** Sole write path for
`task/execution_trace.jsonl`. Append-only (`O_APPEND`, no update path); actions
are a closed enum of 18, each naming its required data keys in `ACTION_SCHEMA`
(missing field ⇒ `exit 2`); `seq` is assigned by the writer and `--seq` is
accepted and ignored, so an agent cannot reorder history; the path is pinned to
`<workspace>/task/`. Subcommands: `emit test-run writeback read check actions`.
This is a different artefact from `bin/ctx`: the trace is per-run evidence and
feeds the gates, the issue context is cross-run memory and feeds handoff.

**8. Fifteen hard gates (`gate/gNN_*.py`).** Each is a standalone Python file
with `GATE_ID`, `GATE_NAME`, `GATE_OWNERS`, `GATE_STOPS`, `check(events,
workspace) -> GateResult` and `self_test()`. CLI contract: `exit 0` pass,
`1` fail, `2` refused, `--self-test` runs the built-in fixtures.

| # | Stops |
|---|---|
| G1 | a run whose declared task_type contradicts its events |
| G2 | done right after opening a PR, or a merge sha before the merge |
| G3 | delivering work that never reaches the issue record |
| G4 | marking a phase done when it contains no work |
| G5 | the same operation failing over and over without escalating |
| G6 | handing over work that covers only part of the acceptance criteria |
| G7 | an agent grading its own work and calling it a pass |
| G8 | entering a phase the previous one never earned |
| G9 | a plan that says one thing and a diff that does another |
| G10 | a pull request aimed at main |
| G11 | a gate defined but never wired into the prompt that should call it |
| G12 | a gate described in prose but never invoked |
| G13 | blocked as a way out rather than a finding |
| G14 | a test that cannot fail |
| G15 | a close-out any of the five objective checks would refuse |

G11 and G12 guard the wiring itself: a gate that is defined and never called is
not a gate (PAS-848/850). `prompts/_prefix.core.md` carries a real invocation
for all fifteen, which is what makes both pass on the real tree.

**9. Verdict and finalize.** `gate/verdict.py` infers `task_type` from the
events (never from a field the agent set) and checks that type's
`must_have_actions`; any one missing is a veto. `VETO_GATES = G1 G2 G6 G7 G14`.
`gate/finalize.py` runs five objective checks and consults nobody: H1 PR status,
H2 review verdict, H3 metadata written back, H4 no open block, H5 iteration
rounds ≤ 3. H1 reaches GitHub through `gh` when it can and reports `UNVERIFIED`
offline rather than passing on nothing.

**10. Rules (`rules/agent-quantities-principles.md`).** The normative statement
of what each gate refuses, how it implements that, and which file carries it.
Where the document and a gate disagree, the gate is right.

**11. Verification (`scripts/verify.sh`, 15 sections).** Contract paths,
executable bits, shell syntax + shellcheck, JSON payloads, `_COMPONENTS` rows,
no committed secrets, assembly smoke (including that the four v2 directories
land and the gates run in place), idempotency via `cksum`, the tooling
contract, the mention gate against real PreToolUse payloads, context-memory
behaviour under concurrency, the delegation fan-out / `/note` / hook-trace
suite, prompt tier assembly, the four trace-writer properties, and the gate
suite. Every gate ships fixtures, so the suite runs without a multica login.

**12. Live team.** Five agents on the Multica server under squad `dev-team`:
`orchestrator` (leader) → `dev` → `test` → `review`, with `dev-debug` on
failure. `sync-agents.py` is the rollout mechanism: it updates records that must
already exist and refuses to create one ("create it first").

## Harness v3 — plan

Six things the running system exposes. The engineering principle is unchanged:
**do not trust an agent's claim about itself; mechanise the quality constraints
as executable gates.** The increment this round is that the space *between*
roles becomes mechanical too.

**1. Freeze the assembly boundary.** `daemon-harness.sh` already does pure disk
assembly (its only `multica` use is `command -v`), and `sync-agents.py` already
refuses to create a record. That is a fact, not a constraint. Make it one:
`verify.sh` fails if `setup.sh` or `daemon-harness.sh` ever contains
`multica <agent|squad|skill|create>`, and item 2 below makes it impossible for
an agent to create a record at all.

**2. One wrapped CLI surface (`bin/mc`), deny the raw one.** Today
`guard-mention.sh` only refuses `issue comment add|update`; `issue status`,
`issue assign`, `issue metadata set` and `squad activity` all fall through, and
every agent still holds the `multica-cli` skill. Add `bin/mc` — a closed
subcommand enum (`issue-get comment-list status assign metadata activity runs`),
out-of-set ⇒ `exit 2`, in the same style as `trace_writer.ACTION_SCHEMA`. Then
make `guard-mention.sh` refuse `multica <verb>` in command position, wrapping
`squad activity` too (Multica's injected Squad Operating Protocol requires that
call, which is exactly why it must be wrapped rather than excepted). The matcher
must tell `multica issue status` (deny) from `grep multica README.md` (allow).
Drop the `multica-cli` skill from all five agents.

**3. Enforce ctx coverage and put a byte budget on prompts.** Agents are told to
write their own ctx section and do not. A prompt checkbox is not enforcement
(Claude treats checkboxes as context). Add `g16_ctx_coverage.py`: a run that
left no section for its own agent fails. Keep the prompt addition to one example
line. Add `g17_prompt_budget.py` — prefixes ≤ 4096 B, an agent's own
instructions ≤ 2560 B, the assembled prompt ≤ 10240 B — so "mind the file size"
is also mechanised.

**4. Make comments carry results, not process.** The root cause is a
contradiction: `_prefix.core.md` says "name the command and paste its output",
which trains every agent to dump its terminal into a comment. Change it: the
command and its output belong in `task/*.log` and the trace's `log_path`; **the
comment is the conclusion for a peer.** Then give each role a fixed output
shape — `test` reports `pass`/`fail` and lists only the failing cases (all-green
is one sentence), `review`/`second-review` list findings and a verdict and never
restate the diff, `dev`/`dev-debug` give what changed plus the verifying command
and its exit code, `orchestrator` gives who was assigned and why. Back it with a
`post-comment` length gate (over 1200 B refused; `--force` overrides but is
recorded in the trace; `--note` exempt).

**5. Second review, then a finalising role.**

```
Dev → Test → Review → second-review
                        ├─ needs_changes → Dev-Debug / Dev → back into the sequence
                        └─ approved ─────→ finalize
                                             ├─ gate/verdict.py
                                             ├─ gate/finalize.py
                                             ├─ gate/contract.py --phase post
                                             ├─ gh pr merge
                                             └─ pr_merged + issue done
```

`second-review` is a new agent with its own context: it sees the diff, the
acceptance criteria and the first reviewer's findings, and nothing about how the
work was done. Its muscle is the external `ocr` reviewer already installed
locally; it judges the output itself. `finalize` is the **only** role allowed to
merge or to write `done` — enforced by `g18_finalize_monopoly.py`, not by
politeness. `finalize.py`'s H2 now requires **two** `review_verdict` events, both
in `{approved, approved_with_caveats}`.

**6. Contract-ise the orchestration.** Each agent gets a `contract.yaml` beside
its `agent.yaml`:

```yaml
name: test
inputs_required:
  - key: pr_url
    kind: trace_event        # trace_event | ctx_field | artifact
    from: dev
produces_required:
  - key: test_run
    kind: trace_event
  - key: agents.test.state
    kind: ctx_field
hand_off_to: [review]
```

`gate/contract.py --agent <name> --phase pre|post` checks it. Pre-flight: every
`inputs_required` must be satisfied by the named producer's trace events and ctx
fields; a missing input emits `escalate_request[reason_code=contract_input_missing]`
and the work does not start. Post-flight: every `produces_required` must be
present, or the handoff is refused; and `handoff_enqueued.next_agent` must be in
the producer's `hand_off_to`. `g19_contract_wired.py` wraps it into the gate set
so G11/G12 force every agent to actually call it.

**Also:** `ALLOWED_ACTORS` gains `second-review` and `finalize`;
`g13.BLOCKED_REASONS` gains `contract_input_missing`; `verify.sh` grows sections
for the assembly boundary, the `bin/mc` enum, the length gate, the contracts and
the four new gates.

## Open questions

Five decisions the design tree branches on. They are independent of each other,
so they are asked in one round. **Each recommendation is the default that will
be implemented**; say which one to change.

**Q1 — How far does the CLI lockdown go?**
(a) Deny every `multica <verb>` in Bash; every action becomes a closed-enum
wrapper under `bin/`. (b) Deny writes only, leave reads as raw calls. (c) Deny
only `agent|squad|skill create|update` plus comment writes.
→ **(a), including `squad activity`.** One rule, no exceptions. (b) leaves a
hole that widens; (c) is where we already are. The cost is a handful of
wrappers; the benefit is that "an agent cannot invent a Multica action" becomes
true.

**Q2 — Where does the second review's independence come from?**
(a) A new in-squad agent `second-review` with its own context. (b) An external
tool call — the locally installed `ocr` reviewer. (c) The same `review` agent
running twice.
→ **(a) as the skeleton, (b) as the muscle.** Independence is a property of the
context, not of the tool: `second-review` must not see the development
transcript. (c) is the PAS-848 failure in a new costume — a reviewer that can
see its own earlier reasoning will not overturn it.

**Q3 — Who maintains the issue context?**
(a) The harness derives it from the trace and agents stop writing ctx.
(b) Agents still write it, but a gate fails a run that left its section empty.
(c) A prompt checkbox.
→ **(b).** (a) demotes ctx to a log: its value is the agent's *judgement*
(decisions, findings), which the trace does not carry. (c) is context, not
enforcement. (b) costs one gate and one example line.

**Q4 — Where does `gate/contract.py` read "input present" from?**
(a) Both ctx and the trace. (b) The trace only. (c) The upstream handoff comment
only.
→ **(a).** Facts live in the trace, judgements live in the ctx; both are what
"upstream delivered" means. (b) misses judgement-shaped inputs such as a review
verdict's meaning. (c) is prose again.

**Q5 — Where is "results, not process" enforced?**
(a) A prompt rule plus a length gate. (b) A prompt rule only. (c) A prompt rule,
a length gate, per-role output templates, **and** relocating the evidence into
`task/*.log` / `log_path` so the "paste its output" contradiction goes away.
→ **(c).** The contradiction is the root cause; a length gate alone would just
truncate evidence that has nowhere else to go.

**Round two** (asked once these are answered, asking now would mean guessing):
after Q1(a), which subcommands does `bin/mc` actually carry? After Q2, does
`second-review` join the `dev-team` squad or stay outside it? After Q5, what is
the length limit and does `--force` stay?
