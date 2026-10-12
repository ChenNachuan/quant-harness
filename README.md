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
