#!/usr/bin/env bash
# Harness repo verification. Run locally or from CI.
#
#   bash scripts/verify.sh
#
# Checks the contract the Multica daemon depends on, then exercises the
# assembly script end to end. Exits non-zero if any check fails.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"


FAIL=0
note() { printf '  %s\n' "$*"; }
ok()   { printf 'ok   %s\n' "$*"; }
bad()  { printf 'FAIL %s\n' "$*" >&2; FAIL=1; }

# The writer keeps one shared trace, or one file per issue. Assertions below
# want the facts, not a filename -- a reader pinned to
# `.multica/task/execution_trace.jsonl` reports "nothing happened" the moment the
# writer changes shape, which is exactly how three checks went red without
# anything being wrong.
traces() {
  local d="$1/.multica/task"
  if [ -f "$d/execution_trace.jsonl" ]; then
    printf '%s\n' "$d/execution_trace.jsonl"
  fi
  if [ -d "$d/execution_traces" ]; then
    find "$d/execution_traces" -name '*.jsonl' | sort
  fi
  return 0
}

# git is optional for the structural checks: a TCC-denied worktree or a plain
# tarball should still get the assembly exercise rather than an early exit.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  HAVE_GIT=1
else
  HAVE_GIT=0
  note "git worktree not readable; tracking-based checks skipped"
fi

# ── 1. Contract paths ────────────────────────────────────────────────
# The daemon executes <clone-root>/harness/setup.sh by exact path. A tracked
# path of Harness/setup.sh works on a case-insensitive macOS checkout and
# then fails on a case-sensitive Linux clone, so assert the exact spelling.
echo "structure"
if [ "$HAVE_GIT" = 1 ]; then
  if git ls-files --error-unmatch harness/setup.sh >/dev/null 2>&1; then
    ok "harness/setup.sh tracked at the exact path"
  else
    bad "harness/setup.sh is not tracked at that exact lowercase path"
    git ls-files | grep -i 'setup\.sh' | while read -r p; do note "saw: $p"; done
  fi
else
  [ -f harness/setup.sh ] && ok "harness/setup.sh present" || bad "harness/setup.sh missing"
fi

for f in \
  harness/setup.sh \
  harness/daemon/daemon-harness.sh \
  harness/daemon/CLAUDE.md \
  harness/daemon/_COMPONENTS \
  harness/daemon/settings.json \
  harness/daemon/env \
  templates/issue-description.md
do
  [ -e "$f" ] && ok "$f exists" || bad "$f is missing"
done

# The issue description is what Plan reads to write ac_checklist and
# assignment. Its section names are the contract between whoever opens the
# issue and Plan — a renamed section is a field Plan silently stops reading,
# and the failure shape is "Plan invented the acceptance criteria", which
# nothing downstream can see. So the names are pinned here, not in prose.
echo "issue template"
IT=templates/issue-description.md
if [ -f "$IT" ]; then
  for s in '## 目标' '## 交付物' '## 完成定义' '## 边界' '## 红线'; do
    if grep -qF "$s" "$IT"; then
      ok "issue-template carries $s"
    else
      bad "issue-template-missing-$(printf '%s' "$s" | tr -d '# '): no $s section — Plan will read it as free prose"
    fi
  done
  # "DoD" is the shorthand the template exists to retire. It resurfaces the
  # moment anyone copies an older issue body forward.
  if grep -qE '^#{1,4}[[:space:]]*DoD\b' "$IT"; then
    bad "issue-template-uses-jargon: a DoD heading is in the template — say 完成定义"
  else
    ok "issue template says 完成定义, not DoD"
  fi
else
  bad "issue-template-missing-entirely: $IT is gone, Plan has no section names to read"
fi

# ── 2. Executable bits ───────────────────────────────────────────────
echo "exec bits"
for f in harness/setup.sh harness/daemon/daemon-harness.sh scripts/verify.sh; do
  if [ "$HAVE_GIT" = 1 ]; then
    if git ls-files -s -- "$f" 2>/dev/null | grep -q '^100755'; then
      ok "$f tracked as executable"
    else
      bad "$f not tracked as executable (chmod +x and commit)"
    fi
  else
    [ -x "$f" ] && ok "$f executable on disk" || bad "$f not executable on disk"
  fi
done

# ── 3. Shell syntax ─────────────────────────────────────────────────
echo "shell syntax"
for f in harness/setup.sh harness/daemon/daemon-harness.sh scripts/verify.sh; do
  if bash -n "$f" 2>/dev/null; then
    ok "bash -n $f"
  else
    bad "bash -n $f reported errors"
  fi
done

if command -v shellcheck >/dev/null 2>&1; then
  # SC2155 fires on daemon-harness.sh's `local obj="$(json_escape ...)"`, which
  # comes from the upstream Multica template. json_escape is a pure printf, so
  # the masked return value is harmless; suppress rather than fork the template.
  shellcheck -S warning -e SC2155 harness/setup.sh harness/daemon/daemon-harness.sh \
    && ok "shellcheck clean" || bad "shellcheck reported findings"

  # verify.sh is ours, so hold it to the full warning level.
  shellcheck -S warning scripts/verify.sh \
    && ok "shellcheck clean (verify.sh)" || bad "shellcheck reported findings in verify.sh"
else
  note "shellcheck not installed; skipped"
fi

# Assembly must not provision records. daemon-harness.sh does disk assembly
# and nothing else: its only use of the multica CLI is `command -v`, so
# quant-context.env can name the binary. A skill, an agent or a squad is a
# record a human provisions and scripts/sync-agents.py updates — never a thing
# setup invents. Checked here, as static text, *before* the assembly smoke
# below: a forbidden call would otherwise run during assembly and kill the
# script before anything named it.
echo "assembly boundary"
BOUNDED='multica[[:space:]]+(agent|squad|skill|create)([[:space:]]|$)'
for f in harness/setup.sh harness/daemon/daemon-harness.sh; do
  HIT="$(grep -nE "$BOUNDED" "$f" 2>/dev/null || true)"
  if [ -n "$HIT" ]; then
    bad "$f creates Multica records"
    printf '%s\n' "$HIT" | while read -r line; do note "$line"; done || true
  else
    ok "$f creates no skill/agent/squad"
  fi
done

# sync-agents.py may update records that already exist. It must never create
# one: `create it first` is the contract, not a limitation to route around.
if grep -qE '"(agent|squad|skill)",[[:space:]]*"create"' scripts/sync-agents.py 2>/dev/null; then
  bad "sync-agents.py issues a create for a Multica record"
else
  ok "sync-agents.py creates no Multica records"
fi

# ── 4. JSON payloads ────────────────────────────────────────────────
echo "json"
python3 -c "import json; json.load(open('harness/daemon/settings.json'))" 2>/dev/null \
  && ok "settings.json parses" || bad "settings.json is not valid JSON"

# ── 5. _COMPONENTS rows ─────────────────────────────────────────────
# Mirrors the parser in daemon-harness.sh: comments and blanks are skipped,
# fields are pipe-separated with '-' meaning empty, and build-cmd may itself
# contain '|' so it is the remainder after the fourth separator.
echo "component rows"
# One parser, scripts/component-rows.sh. There used to be three copies of this
# split -- daemon-harness.sh, here, and .github/workflows/ci.yml -- and they
# agreed until they did not. A disagreement drops a component silently.
if COMP_ROWS="$(bash scripts/component-rows.sh harness/daemon/_COMPONENTS 2>&1)"; then
  rows=$(printf '%s\n' "$COMP_ROWS" | grep -c . || true)
  # `printf '%s\n' "$empty"` emits one empty line, which read then reported as
  # `row '' -> @`. Only real rows count.
  if [ "$rows" -gt 0 ]; then
    printf '%s\n' "$COMP_ROWS" | while IFS=$'\t' read -r name repo ref _ _; do
      [ -n "$name" ] || continue
      ok "row '$name' -> $repo@$ref"
    done
  fi
  note "component rows parsed: $rows"
else
  bad "the shared _COMPONENTS parser refused the shipped file: $COMP_ROWS"
fi

# A build-cmd is a command line, not a token. `xargs` was trimming it: it
# strips quotes (`make CFLAGS="-O2 -g"` became `make CFLAGS=-O2 -g` -- a
# different command), collapses runs of whitespace, and dies on an unmatched
# quote with `xargs: unterminated quote` and exit 1, a tool crash where a row
# was meant to be read. Trim whitespace; do not rewrite the command.
ROWCMP_PY="$(mktemp)"
cat > "$ROWCMP_PY" <<'RCMPY'
import subprocess, tempfile
from pathlib import Path

bad = []
def want(label, got, expected):
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s: got %r, want %r" % (label, got, expected))

td = Path(tempfile.mkdtemp())

def parse(row):
    f = td / "one"
    f.write_text(row + "\n", encoding="utf-8")
    r = subprocess.run(["bash", "scripts/component-rows.sh", str(f)],
                       capture_output=True, text=True)
    fields = r.stdout.rstrip("\n").split("\t") if r.returncode == 0 else []
    return r.returncode, (fields[4] if len(fields) > 4 else "")

cases = [
    ('comp|r|f|-|make CFLAGS="-O2 -g"', 'make CFLAGS="-O2 -g"'),
    ('comp|r|f|-|printf "a\\tb" && make', 'printf "a\\tb" && make'),
    ('comp|r|f|-|awk -F"\\t" "{print}"', 'awk -F"\\t" "{print}"'),
    ('comp|r|f|-|echo "unclosed && make', 'echo "unclosed && make'),
    ('comp|r|f|-|make   all', 'make   all'),
    ('comp|r|f|-|   spaced   ', 'spaced'),
]
for row, expect in cases:
    rc, cmd = parse(row)
    want("build-cmd survives intact (%r)" % expect[:28], (rc, cmd), (0, expect))

want("a name/repo/ref is still trimmed",
     parse("  n  |  r  |  f  |  -  |  -  ")[:2], (0, ""))

print("row-field problems: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
RCMPY
if RCOUT="$(python3 -I "$ROWCMP_PY" 2>&1)"; then
  ok "a build-cmd is read as a command line, not tokenised"
else
  bad "component row field handling: $RCOUT"
fi
rm -f "$ROWCMP_PY"

# The parser is the only reader, so what it does to a short row is what the
# daemon does. A two-field row must be a hard error, not a dropped component.
SHORT_TMP="$(mktemp)"
printf 'name|repo\n' > "$SHORT_TMP"
if bash scripts/component-rows.sh "$SHORT_TMP" >/dev/null 2>&1; then
  bad "a two-field _COMPONENTS row parsed as complete"
else
  ok "a two-field _COMPONENTS row is refused by the shared parser"
fi
rm -f "$SHORT_TMP"

G13_PY="$(mktemp)"
cat > "$G13_PY" <<'G13PY'
import sys
sys.path.insert(0, ".")
from gates import _lib, g13_blocked_reason as g13

bad = []
def want(label, got, expected):
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s: got %r, want %r" % (label, got, expected))

def claim(actor, reason, seq=1, with_evidence=None):
    return {"action": "blocked_set", "actor": actor, "phase": "M-1", "seq": seq,
            "data": {"reason_code": reason,
                     "evidence": with_evidence if with_evidence is not None else "x" * 30}}

# A rejected claim goes back to the seat that made it. A single module-level
# BOUNCE_TARGET sends every seat's work to `dev` -- a test engineer's
# unsubstantiated block lands on the implementer, who did not write it and
# cannot answer for it. G17 already solves this with detail["bounce_to"].
for seat in ("dev-debug", "test", "review", "plan", "orchestrator"):
    r = g13.check([claim(seat, "not_a_real_reason")])
    want("bounce goes back to %s" % seat,
         _lib.resolve_bounce(g13, r), seat)

# And a substantiated claim is not a bounce at all. `infra_unavailable` also
# needs an anchor in its evidence -- this is the "a wall leaves a mark" rule.
r = g13.check([claim("dev-debug", "infra_unavailable",
                     with_evidence="uv sync failed with Connection refused "
                                   "to pypi.org after 3 retries; exit status 1")])
want("a substantiated claim passes", r.passed, True)

# The override must still be honoured when the check knows better, and an
# off-enum override must fall back rather than invent a role.
r = g13.check([claim("dev", "bad")])
r.detail["bounce_to"] = "nonexistent"
want("an off-enum override falls back to the module default",
     _lib.resolve_bounce(g13, r), "dev")

print("G13 problems: %d" % len(bad))
for b in bad:
    print("  " + b)
sys.exit(1 if bad else 0)
G13PY
if G13OUT="$(python3 -I "$G13_PY" 2>&1)"; then
  ok "a rejected claim goes back to the seat that made it"
else
  bad "g13 bounce: $G13OUT"
fi
rm -f "$G13_PY"

# --- #25: a dropped mention is not a delivery --------------------------------
# post-comment already reads `trigger_outcomes` -- it prints each target's
# reason_code -- and then ignores that fact when deciding whether to write the
# delivery writeback G20 accepts as proof the dispatch woke someone. A note and
# a no-mention body are already excluded; a mention Multica recorded and
# dropped still produces `field=comment`.
J25_PY="$(mktemp)"
cat > "$J25_PY" <<'J25PY'
import json, os, subprocess, sys, tempfile, shutil
from pathlib import Path

bad = []
def want(label, ok, detail=""):
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s %s" % (label, detail))

ROOT = Path(".").resolve()
PC = ROOT / "bin" / "post-comment"
td = Path(tempfile.mkdtemp())
ws = td / "ws"; ws.mkdir()
repo = td / "repo"; repo.mkdir()
fakebin = td / "bin"; fakebin.mkdir()
ctxdir = td / "ctx"; ctxdir.mkdir()
(ctxdir / "roster.json").write_text(json.dumps({
    "fetched_at": 1,
    "agents": [{"name": "Dev", "id": "11111111-1111-1111-1111-111111111111",
                "archived": False}],
    "squads": [],
}), encoding="utf-8")

# The multica stub answers with whatever trigger_outcomes the case wants.
(fakebin / "multica").write_text("""#!/usr/bin/env bash
if [ "$1" = "issue" ] && [ "$2" = "comment" ] && [ "$3" = "add" ]; then
  cat "$FAKE_OUTCOMES"; exit 0
fi
if [ "$1" = "issue" ] && [ "$2" = "get" ]; then
  echo '{"identifier":"QUANT-901","key":"QUANT-901","id":"QUANT-901","title":"t"}'; exit 0
fi
exit 0
""", encoding="utf-8")
(fakebin / "multica").chmod(0o755)
(fakebin / "ctx").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
(fakebin / "ctx").chmod(0o755)

outcomes_file = td / "outcomes.json"

def run(body, outcomes):
    outcomes_file.write_text(json.dumps(outcomes), encoding="utf-8")
    bodyf = td / "body.md"
    bodyf.write_text(body, encoding="utf-8")
    # Read whatever layout the writer used -- shared, per-issue, or both --
    # and reset the whole trace between cases. A test pinned to one filename
    # goes red the moment the writer moves, which is what happened here: the
    # per-issue layout landed and this assertion read an empty file and
    # reported "actions=[]" as if the tool had done nothing.
    shutil.rmtree(ws / ".multica" / "task", ignore_errors=True)
    e = dict(os.environ)
    e["PATH"] = f"{fakebin}:{e['PATH']}"
    e["QUANT_WORKSPACE"] = str(ws)
    e["QUANT_CONTEXT_DIR"] = str(ctxdir)
    e["FAKE_OUTCOMES"] = str(outcomes_file)
    subprocess.run(["bash", str(PC), "QUANT-901", "--content-file", str(bodyf),
                    "--agent", "dev"], capture_output=True, text=True,
                   env=e, cwd=str(repo))
    out = []
    files = [ws / ".multica" / "task" / "execution_trace.jsonl"]
    per = ws / ".multica" / "task" / "execution_traces"
    if per.is_dir():
        files += sorted(per.glob("*.jsonl"))
    for f in files:
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out

def wrote_delivery(events):
    return any(
        e.get("action") == "writeback"
        and str((e.get("data") or {}).get("field", "")) in ("comment", "pr_url")
        for e in events
    )

BODY = "Go ahead, [@Dev](mention://agent/11111111-1111-1111-1111-111111111111)\n"

# A mention Multica recorded and dropped is not a delivery. The response says
# so; the writeback used to be written anyway, and G20 accepts any later write
# as proof the handoff reached its target.
ev = run(BODY, {"id": "c1", "trigger_outcomes": [
    {"target_id": "11111111-1111-1111-1111-111111111111",
     "reason_code": "no_invoke_permission"}]})
want("a dropped mention writes no delivery writeback",
     not wrote_delivery(ev),
     "actions=%s" % [e.get("action") for e in ev])

# Positive control: one that fired IS a delivery.
ev = run(BODY, {"id": "c2", "trigger_outcomes": [
    {"target_id": "11111111-1111-1111-1111-111111111111"}]})
want("a fired mention does write a delivery writeback",
     wrote_delivery(ev),
     "actions=%s" % [e.get("action") for e in ev])

# And every mention dropped is still not a delivery, even with several.
ev = run(BODY, {"id": "c3", "trigger_outcomes": [
    {"target_id": "11111111-1111-1111-1111-111111111111", "reason_code": "offline"},
    {"target_id": "22222222-2222-2222-2222-222222222222", "reason_code": "denied"}]})
want("all-dropped outcomes write no delivery writeback",
     not wrote_delivery(ev),
     "actions=%s" % [e.get("action") for e in ev])

shutil.rmtree(td, ignore_errors=True)
print("J#25 problems: %d" % len(bad))
for b in bad:
    print("  " + b)
sys.exit(1 if bad else 0)
J25PY
if J25OUT="$(python3 -I "$J25_PY" 2>&1)"; then
  ok "a dropped mention is not a delivery"
else
  bad "delivery evidence: $J25OUT"
fi
rm -f "$J25_PY"

# --- O: CI and release say things the tree does not honour ------------------
O_PY="$(mktemp)"
cat > "$O_PY" <<'OPY'
import re, subprocess, pathlib, sys

bad = []
def want(label, ok, detail=""):
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s %s" % (label, detail))

mk = pathlib.Path("Makefile").read_text(encoding="utf-8")
# #185 + an insertion accident: `.PHONY: ... clea sync-applyn` named two
# targets that do not exist and left the two real ones un-phonied. A file or
# directory named `clean` then makes `make clean` a silent no-op.
m = re.search(r"^\.PHONY:(.*)$", mk, re.M)
phony = set((m.group(1) if m else "").split())
# `.PHONY:` itself matches a `name:` line. Exclude the special targets by name
# rather than by accident of spelling.
targets = set(re.findall(r"^([A-Za-z0-9_.-]+):", mk, re.M)) - {".PHONY", "test"}
want("every Makefile target is .PHONY",
     targets <= phony, f"targets={sorted(targets)} phony={sorted(phony)}")
want(".PHONY names no phantom target",
     phony <= targets | {"test"}, f"phantom={sorted(phony - targets - {'test'})}")

rel = pathlib.Path(".github/workflows/release.yml").read_text(encoding="utf-8")
ci = pathlib.Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

# #75 A `v*` tag on a work-in-progress branch, or a re-tag of an older
# unreviewed commit, becomes a GitHub Release whose notes tell operators to pin
# that ref. Nothing checks the tag is reachable from the branch CI verifies.
want("release checks the tag is reachable from main",
     bool(re.search(r"merge-base|is-ancestor|ancestor", rel)),
     "any v* tag is published as a supported pin")

# #77 The workflow comment anticipates a tag being deleted and re-pushed
# (that is why cancel-in-progress is false), but the second run then reaches
# `gh release create` for a release that already exists and goes red.
want("release is idempotent on a re-pushed tag",
     bool(re.search(r"gh release (view|get)\b|release already exists|already published", rel)),
     "a re-pushed tag turns an already-published release red")

# #72 `2>/dev/null` throws away git's own diagnostic, so a DNS/auth/404
# failure is reported only as "cannot resolve repo@ref". Strip comments first:
# the note explaining the fix is the one place that still spells the old form.
ci_code = "\n".join(
    ln for ln in ci.splitlines()
    if not ln.lstrip().startswith("#") and not ln.lstrip().startswith("//")
)
want("ci surfaces the git error on a resolve failure",
     "2>/dev/null" not in ci_code and "GIT_TERMINAL_PROMPT=0" in ci_code,
     "git's diagnostic is discarded")

# #183 the area dropdown must offer the areas this tree actually has.
bug = pathlib.Path(".github/ISSUE_TEMPLATE/bug_report.yml").read_text(encoding="utf-8")
for area in ("schemas/", "squads/", "rules/", "templates/"):
    want(f"bug template offers {area}", area in bug)

# #184 one parser for _COMPONENTS. Three copies agreed today and a format
# change has to land in three places, with a silent failure mode.
comp = pathlib.Path("scripts/component-rows.sh")
want("one _COMPONENTS parser exists", comp.is_file(),
     "the row format is parsed in three places")
if comp.is_file():
    want("ci.yml uses the shared parser", "component-rows" in ci)
    want("verify.sh uses the shared parser",
         "component-rows" in pathlib.Path("scripts/verify.sh").read_text(encoding="utf-8"))
    dh = pathlib.Path("harness/daemon/daemon-harness.sh").read_text(encoding="utf-8")
    want("daemon-harness.sh uses the shared parser", "component-rows" in dh)

print("O problems: %d" % len(bad))
for b in bad:
    print("  " + b)
sys.exit(1 if bad else 0)
OPY
if OOUT="$(python3 -I "$O_PY" 2>&1)"; then
  ok "CI/release: phony targets, a tag that means what it says, one parser"
else
  bad "CI/release: $OOUT"
fi
rm -f "$O_PY"


# A row the parser refuses must stop the run, not truncate the list.
# `while … done < <(parser)` swallows the parser's non-zero exit -- the loop
# sees EOF and finishes cleanly -- so a malformed row dropped every component
# after it and the run still reported success. That is worse than the old
# warn-and-skip: at least then the rest assembled.
ROWFIX_PY="$(mktemp)"
cat > "$ROWFIX_PY" <<'RFPY'
import re, subprocess, tempfile, os
from pathlib import Path

bad = []
def want(label, ok, detail=""):
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s %s" % (label, detail))

td = Path(tempfile.mkdtemp())
rows = td / "_COMPONENTS"
rows.write_text(
    "good1|https://example.invalid/a.git|main|-|-\n"
    "BROKEN\n"
    "good2|https://example.invalid/b.git|main|-|-\n",
    encoding="utf-8")

# The parser itself: one bad row is a hard error, and the rows after it are
# not silently dropped from its output either -- it stops and says so.
p = subprocess.run(["bash", "scripts/component-rows.sh", str(rows)],
                   capture_output=True, text=True)
want("the parser refuses a malformed row", p.returncode != 0)
want("the parser names the row", "BROKEN" in (p.stderr + p.stdout))
want("the parser emits no row after a bad one", "good2" not in p.stdout)

# The consuming loop must see the failure. A process substitution hides it;
# the reader has to check the parse before trusting the stream.
dh = Path("harness/daemon/daemon-harness.sh").read_text(encoding="utf-8")
want("daemon-harness honours the parser's exit status",
     "if ! \"$ROW_PARSER\"" in dh or "if ! \"$ROW_PARSER\"" in dh.replace("'$ROW_PARSER'", '"$ROW_PARSER"'),
     "the parse result is read without checking whether parsing succeeded")
# Only the parser feed matters. A process substitution elsewhere (listing
# version dirs) is fine; the one that swallows an exit status is the one that
# reads the parse. Match the line itself -- taking "everything after the last
# mention of ROW_PARSER" let the mutated form through, because the mutation
# mentions ROW_PARSER on that very line.
dh_code = "\n".join(
    ln for ln in dh.splitlines() if not ln.lstrip().startswith("#")
)
swallows = re.search(r"done\s*<\s*<\(.*ROW_PARSER", dh_code)
want("daemon-harness does not feed the loop from a process substitution",
     swallows is None,
     "a non-zero parser exit is swallowed by %r"
     % (swallows.group(0) if swallows else ""))
want("daemon-harness refuses a partial component set",
     "partial component set" in dh)

print("row-parse problems: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
RFPY
if RFOUT="$(python3 -I "$ROWFIX_PY" 2>&1)"; then
  ok "a malformed _COMPONENTS row stops the run instead of truncating it"
else
  bad "component row failure handling: $RFOUT"
fi
rm -f "$ROWFIX_PY"

# --- M: sync-agents, one rewrite and two-way reconciliation --------------
M_PY="$(mktemp)"
cat > "$M_PY" <<'MPY'
import sys, json, copy, inspect, importlib.util
from pathlib import Path

bad = []
def want(label, ok, detail=""):
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s %s" % (label, detail))

spec = importlib.util.spec_from_file_location("sync", "scripts/sync-agents.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

# #67 The agent path rewrites harness paths and refuses a leftover; the squad
# path pushes the file verbatim. squads/dev-team.md tells the leader to use
# bin/ctx, bin/post-comment and bin/mention -- left relative, those resolve
# against the per-run workdir, which contains no bin/, and a run invents its
# own. This is the failure the rewrite exists to prevent, in the one path that
# never got it.
squads = sync.load_squads()
sq = squads[0]
instr = sq["instructions"] or ""
bare = [d for d in ("bin/", "gates/", "tools/", "rules/")
        if d in instr and f"$HARNESS_ROOT/{d}" not in instr.replace(f"$HARNESS_ROOT/{d}", "")]
import re
leftover = re.findall(r"(?<!HARNESS_ROOT/)\b(bin|gates|tools|rules)/", instr)
want("squad instructions have no relative harness path",
     not leftover, "found %r" % leftover[:5])
want("squad instructions carry $HARNESS_ROOT",
     "$HARNESS_ROOT" in instr,
     "squad prompt was pushed raw")

# One helper, both paths. A second copy of the rewrite is the drift the review
# is about; the agent path must go through the same function.
if hasattr(sync, "postprocess_instructions"):
    psrc = inspect.getsource(sync.postprocess_instructions)
    want("postprocess_instructions rewrites paths",
         "rewrite_harness_paths" in psrc)
    want("postprocess_instructions substitutes @HARNESS_ROOT@",
         "@HARNESS_ROOT@" in psrc)
    want("postprocess_instructions refuses a leftover",
         "leftover" in psrc.lower() or "LEFTOVER" in psrc)
    asrc = inspect.getsource(sync.assemble_prompt)
    want("assemble_prompt goes through the shared helper",
         "postprocess_instructions" in asrc)
else:
    want("postprocess_instructions exists as one shared helper", False)

# #171 A squad whose `instructions:` key was removed makes the value empty,
# which short-circuits to `keep instructions` -- a claim of equality nobody
# checked, while the old unreviewed prompt stays live.
msrc = inspect.getsource(sync.main)
shortcircuit = re.search(
    r'if sq\["instructions"\]\s+and\s+\(live\.get\("instructions"\)', msrc)
want("empty squad instructions are not reported as 'keep'",
     shortcircuit is None,
     "the empty case still short-circuits past the comparison")

# #172 Membership reconciliation is add/update-only. A member removed from
# squads/dev-team.yaml stays on the server and the run prints success.
want("membership reconciliation reports drift for removed members",
     any(k in msrc for k in
         ("not in the template", "no longer", "removed member", "extra member",
          "member remove", "member delete", "drift")),
     "extras are never compared")

# #169 resolve_ids collapses duplicates silently and keeps archived records.
# bin/mention excludes archived; this script can resolve to an archived id and
# then update a record no agent runs, printing success.
# The rules live in the shared indexer; resolve_ids is now three calls.
rsrc = inspect.getsource(sync.resolve_ids)
isrc = inspect.getsource(sync._index) if hasattr(sync, "_index") else ""
want("resolve_ids skips archived records",
     "archived" in rsrc or "archived_at" in isrc)
want("resolve_ids refuses a duplicated live name",
     "SyncError" in isrc and "duplicate" in isrc.lower())

# #170 Uniqueness is checked on the harness `name` only, while every lookup is
# keyed on `server_name`. Two templates sharing a server_name (copy-paste of an
# agent dir where only `name:` was edited) both resolve to one live record and
# the last silently wins.
want("server_name uniqueness is validated",
     bool(re.search(r"server_name[^\n]{0,80}duplicat|duplicat[^\n]{0,80}server_name",
                    msrc, re.I)),
     "only the harness name is checked")

# #168 multica.squad is required and then never read. A typo passes
# --check-only and the agent is silently left unmanaged.
want("multica.squad is cross-checked against the squad templates",
     "claims squad" in msrc or "neither its" in msrc or "not a squad template" in msrc,
     "the field is required and then never used")

# #218 (remainder) --only filtered squads already, but load_agents() is still
# called a second time to rebuild a list that already existed.
# Count calls, not the word. The `def`, the comment and the call all spell
# `load_agents()`, and a fixture that counts the word proves nothing.
# Count calls, not the word. The `def`, the comment and the call all spell
# `load_agents()`, and a fixture that counts the word proves nothing.
code_only = "\n".join(
    ln for ln in msrc.splitlines() if not ln.lstrip().startswith("#")
)
calls = len(re.findall(r"(?<!def )\bload_agents\(\)", code_only))
want("agent templates are loaded once",
     calls <= 1,
     "load_agents() called %d times" % calls)

print("M problems: %d" % len(bad))
for b in bad:
    print("  " + b)
sys.exit(1 if bad else 0)
MPY
if MOUT="$(python3 -I "$M_PY" 2>&1)"; then
  ok "sync-agents: one rewrite, and a roster that reconciles both ways"
else
  bad "sync-agents: $MOUT"
fi
rm -f "$M_PY"


# ── 6. No committed secrets ─────────────────────────────────────────
echo "secrets"
if [ "$HAVE_GIT" = 1 ]; then
  # The pattern is assembled from parts so this file does not itself contain a
  # secret-shaped literal. The old `grep -v scripts/verify.sh` dropped *every*
  # line of this file from the scan, so a real secret committed here would
  # have been the one place the scanner could not see.
  _PAT='ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|mu''l_[A-Za-z0-9]{20,}|mc''n_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
  if git grep -nEI "$_PAT" -- .; then
    bad "a secret-shaped string is tracked"
  else
    ok "no secret-shaped strings tracked"
  fi
else
  note "skipped (no git)"
fi

# ── 7. Assembly smoke ───────────────────────────────────────────────
# Run the entrypoint the way the daemon does and assert what it produces.
echo "assembly smoke"
WS="$(mktemp -d)"
trap 'rm -rf "$WS"' EXIT

MULTICA_WORKSPACE_DIR="$WS" \
MULTICA_HARNESS_REPO="file://$ROOT" \
MULTICA_HARNESS_REF="main" \
MULTICA_HARNESS_DIR="$ROOT" \
  bash harness/setup.sh >/dev/null

[ -f "$WS/plugins.conf" ]                && ok "plugins.conf written"                || bad "plugins.conf missing"
[ -f "$WS/harness-components.json" ]     && ok "harness-components.json written"     || bad "harness-components.json missing"
[ -d "$WS/harness" ]                     && ok "harness/ present"                     || bad "harness/ missing"
[ -f "$WS/claude-config/CLAUDE.md" ]     && ok "claude-config/CLAUDE.md written"     || bad "claude-config/CLAUDE.md missing"
[ -f "$WS/claude-config/settings.json" ] && ok "claude-config/settings.json written" || bad "claude-config/settings.json missing"

if cmp -s harness/daemon/CLAUDE.md "$WS/claude-config/CLAUDE.md"; then
  ok "CLAUDE.md copied byte-identically"
else
  bad "claude-config/CLAUDE.md differs from harness/daemon/CLAUDE.md"
fi

if [ "$(cat "$WS/harness-components.json")" = "[]" ]; then
  ok "harness-components.json is [] with no components"
else
  bad "harness-components.json expected [] got: $(cat "$WS/harness-components.json")"
fi

# plugins.conf must be the header and nothing else while _COMPONENTS is empty.
if [ "$(grep -cvE '^[[:space:]]*(#|$)' "$WS/plugins.conf")" -eq 0 ]; then
  ok "plugins.conf carries no plugin paths (empty _COMPONENTS)"
else
  bad "plugins.conf has plugin paths but _COMPONENTS has no plugin rows"
fi

# Quant platform tooling must land where the hooks resolve it.
for f in \
  "$WS/bin/ctx" "$WS/bin/mention" "$WS/bin/post-comment" "$WS/bin/orch-reconcile" \
  "$WS/bin/plan-intake" \
  "$WS/bin/gate-bypass" "$WS/bin/prod-approve" "$WS/bin/third-party-review" \
  "$WS/bin/mc" \
  "$WS/hooks/guard-mention.sh" "$WS/hooks/require-context.sh" \
  "$WS/schemas/issue-context.schema.json" \
  "$WS/agents/dev/contract.yaml" \
  "$WS/quant-context.env"
do
  [ -e "$f" ] && ok "assembled $(basename "$f")" || bad "assembled output missing: $f"
done

# Harness v2: the prompt tiers, the trace writer, the executable gates and
# their spec. A run must be able to execute the gates from its own workspaces
# root — a gate that lives only in the harness clone is a gate the agent cannot
# reach.
for f in \
  "$WS/prompts/_prefix.core.md" "$WS/prompts/_prefix.worker.md" \
  "$WS/prompts/_prefix.dev.md" \
  "$WS/tools/trace_writer.py" \
  "$WS/gates/verdict.py" "$WS/gates/finalize.py" "$WS/gates/_lib.py" \
  "$WS/rules/agent-quantities-principles.md" \
  "$WS/templates/issue-description.md"
do
  [ -e "$f" ] && ok "assembled $(basename "$f")" || bad "assembled output missing: $f"
done

NGATES="$(find "$WS/gates" -maxdepth 1 -name 'g[0-9][0-9]_*.py' 2>/dev/null | wc -l | tr -d ' ')"
NSRC="$(find gates -maxdepth 1 -name 'g[0-9][0-9]_*.py' 2>/dev/null | wc -l | tr -d ' ')"
if [ "$NGATES" -eq "$NSRC" ] && [ "$NGATES" -ge 15 ]; then
  ok "assembled all $NGATES gate modules"
else
  bad "assembled $NGATES gate modules, expected $NSRC (and at least 15)"
fi

if find "$WS/tools" "$WS/gates" -type d -name __pycache__ 2>/dev/null | grep -q .; then
  bad "assembly shipped __pycache__ into the workspaces root"
else
  ok "assembly ships no __pycache__"
fi

for f in "$WS/bin/ctx" "$WS/bin/mention" "$WS/bin/post-comment" "$WS/bin/orch-reconcile" \
         "$WS/bin/plan-intake" \
         "$WS/bin/gate-bypass" "$WS/bin/prod-approve" "$WS/bin/third-party-review" \
         "$WS/bin/mc" \
         "$WS/hooks/guard-mention.sh" "$WS/hooks/require-context.sh" \
         "$WS/tools/trace_writer.py"; do
  [ -x "$f" ] && ok "$(basename "$f") is executable" || bad "$(basename "$f") is not executable"
done

# Run the gates from the assembled root to prove they work there. Write no
# bytecode: a __pycache__ created here would show up as a change in the
# idempotency snapshot below, and the test would be measuring its own litter.
# `-B`, not PYTHONDONTWRITEBYTECODE — `-I` implies `-E`, which ignores PYTHON*
# environment variables and would silently drop that one.
if python3 -I -B "$WS/gates/verdict.py" --help >/dev/null 2>&1 \
   && python3 -I -B "$WS/gates/g01_task_type.py" --self-test >/dev/null 2>&1; then
  ok "assembled gates are executable in place"
else
  bad "assembled gates do not run from the workspaces root"
fi

if find "$WS/tools" "$WS/gates" -type d -name __pycache__ 2>/dev/null | grep -q .; then
  bad "running the assembled gates left __pycache__ in the workspaces root"
else
  ok "assembled gates leave no __pycache__ behind"
fi

# agent.yaml and instructions.md are runtime state, not sync-agents-only
# templates. `iter_agent_dirs()` requires `agent.yaml`, and without both files
# the four prompt/contract gates see zero roles and report success while
# measuring nothing: G21 "0B of prompt", G22 "0 role(s)", G11 "0 prompt(s)".
# That shipped once. The gates must be run from the assembled root and made to
# say a non-zero number -- a green run that measured the wrong tree is exactly
# the failure this check exists to refuse.
for f in "$WS/agents/dev/agent.yaml" "$WS/agents/dev/instructions.md"; do
  [ -e "$f" ] && ok "assembled $(basename "$f")" || bad "assembled output missing: $f"
done

# Each gate reports its own count. Read that number rather than "any digit in
# the output": G21's evidence also carries the budget ceiling (10240), and the
# gate id itself is digits (`G21`), so both a bare digit test and a sloppy
# "number before the label" pass through this file called a 0-role measurement
# a pass. Match the phrase each gate actually prints.
for pair in \
  "g21_prompt_budget:largest assembled [0-9]+" \
  "g22_contract_wired:[0-9]+ role" \
  "g11_no_orphan_gates:[0-9]+ prompt" \
  "g12_gates_wired:[0-9]+ owner/gate pair"; do
  g="${pair%%:*}"; pat="${pair#*:}"
  # `|| GRC=$?` -- a plain `GOUT="$(...)"` followed by `GRC=$?` aborts the
  # whole run under `set -e` the moment the gate exits non-zero, which is
  # exactly when this check has something to say.
  GRC=0
  GOUT="$(cd "$WS" && python3 -I -B "gates/$g.py" --workspace . 2>&1)" || GRC=$?
  # `|| true` on both greps. Under `set -euo pipefail` a pattern that matches
  # nothing exits 1 and takes the whole verify run with it -- the check that
  # exists to report a vacuous green was aborting the suite instead.
  N="$( { printf '%s\n' "$GOUT" | grep -oE "$pat" || true; } \
        | { grep -oE '[0-9]+' || true; } | tail -1)"
  if [ "$GRC" -eq 0 ] && [ -n "$N" ] && [ "$N" -gt 0 ] 2>/dev/null; then
    ok "$g sees real roles in the assembled root (count=$N)"
  else
    bad "$g in the assembled root is a vacuous green: rc=$GRC count='$N' -- $(printf '%s' "$GOUT" | tail -1 | head -c 130)"
  fi
done

# The smoke above ran `--help` and `--self-test`, neither of which touches a
# real judgement — which is how the assembled root stayed green while being
# unusable. These run the checks an agent actually runs, per
# prompts/_prefix.core.md.
#
# 1. `contract.py --phase pre` is what every role runs before it starts. It
#    loads its template reader out of scripts/, which assembly never copied,
#    so every run began with `contract: template reader failed`. The contract
#    itself may legitimately refuse on an empty workspace — that is a named
#    verdict — but a missing reader is not a verdict, it is a broken tool.
OUT="$(cd "$WS" && python3 -I -B gates/contract.py --agent plan --phase pre 2>&1 || true)"
if printf '%s' "$OUT" | grep -Eq 'template reader failed|No such file or directory'; then
  bad "assembled contract.py cannot load its template reader: $(printf '%s' "$OUT" | tr -d '\n' | head -c 160)"
else
  ok "assembled contract.py gets as far as a named verdict"
fi

# 2. The prompt/contract gates introspect agents/<role>/. Assembly shipped
#    only contract.yaml, so they saw zero roles: G21 reported success while
#    measuring 0B of prompt, and G22 reported "0 role(s), every contract
#    present and called".
NROLE="$(cd "$WS" && python3 -I -B -c "
import sys; sys.path.insert(0, '.')
from gates._lib import iter_agent_dirs
print(len(list(iter_agent_dirs())))
" 2>/dev/null || echo 0)"
if [ "${NROLE:-0}" -ge 7 ]; then
  ok "assembled root exposes the $NROLE role templates the gates introspect"
else
  bad "assembled root exposes $NROLE role template(s) — the prompt and contract gates see nothing"
fi

OUT="$(cd "$WS" && python3 -I -B gates/g21_prompt_budget.py --workspace . 2>&1 || true)"
if printf '%s' "$OUT" | grep -Eq 'largest assembled 0B|0 prompt'; then
  bad "G21 reported success while measuring nothing: $(printf '%s' "$OUT" | tr -d '\n' | head -c 120)"
else
  ok "G21 measures real prompts from the assembled root"
fi

OUT="$(cd "$WS" && python3 -I -B gates/g22_contract_wired.py --workspace . 2>&1 || true)"
if printf '%s' "$OUT" | grep -Eq '0 role\(s\)'; then
  bad "G22 reported success with zero roles in view: $(printf '%s' "$OUT" | tr -d '\n' | head -c 120)"
else
  ok "G22 sees the assembled roles"
fi

# 3. G11 is the inverse failure: with no prompt for any owner it reports every
#    pair unwired, so a run is red before it starts. Seeing the templates fixes
#    both directions.
OUT="$(cd "$WS" && python3 -I -B gates/g11_no_orphan_gates.py --workspace . 2>&1 || true)"
if printf '%s' "$OUT" | grep -q 'owner has no prompt'; then
  bad "G11 cannot see an owner prompt in the assembled root"
else
  ok "G11 sees the assembled owner prompts"
fi

# The template token must be gone and the hooks must point at the assembled
# copy, not at the harness repo — the repo is re-cloned on every harness sync.
if grep -q '@HOOKS_DIR@' "$WS/claude-config/settings.json"; then
  bad "settings.json still contains the @HOOKS_DIR@ token"
else
  ok "settings.json hook paths substituted"
fi

if grep -qF "$WS/hooks/" "$WS/claude-config/settings.json"; then
  ok "settings.json hooks point at the assembled hooks dir"
else
  bad "settings.json hooks do not point at $WS/hooks/"
fi

if grep -qF "QUANT_CONTEXT_DIR=" "$WS/quant-context.env"; then
  ok "quant-context.env carries QUANT_CONTEXT_DIR"
else
  bad "quant-context.env is missing QUANT_CONTEXT_DIR"
fi

# The hook path is spliced into a JSON string literal. `sed` interprets `&`,
# `|` and `\` in its replacement and does nothing about `"`, so a workspaces
# root with any of those produced a wrong path or invalid JSON — and Claude
# drops a settings file it cannot parse, silently unwiring both hooks. `&` is
# the realistic one: it expands to the whole match, so the path came out
# mangled rather than obviously broken.
WSJ="$(mktemp -d)/R&D workspace"
mkdir -p "$WSJ"
MULTICA_WORKSPACE_DIR="$WSJ" \
MULTICA_HARNESS_REPO="file://$ROOT" \
MULTICA_HARNESS_REF="main" \
MULTICA_HARNESS_DIR="$ROOT" \
  bash harness/setup.sh >/dev/null 2>&1 || true
if python3 -I -c "
import json, sys
doc = json.load(open(sys.argv[1], encoding='utf-8'))
sys.exit(0 if sys.argv[2] in json.dumps(doc, ensure_ascii=False) else 1)
" "$WSJ/claude-config/settings.json" "$WSJ/hooks" 2>/dev/null; then
  ok "settings.json carries a workspaces path verbatim"
else
  bad "settings.json mangled a workspaces path containing sed metacharacters"
fi
rm -rf "$(dirname "$WSJ")"

# ── 8. Idempotency ──────────────────────────────────────────────────
# Re-running must be a no-op. cksum is POSIX and present on both macOS and
# Linux; md5sum is not on stock macOS.
snapshot() { find "$1" -type f -print0 | sort -z | xargs -0 cksum; }

echo "idempotency"
before="$(snapshot "$WS")"
MULTICA_WORKSPACE_DIR="$WS" \
MULTICA_HARNESS_REPO="file://$ROOT" \
MULTICA_HARNESS_REF="main" \
MULTICA_HARNESS_DIR="$ROOT" \
  bash harness/setup.sh >/dev/null
after="$(snapshot "$WS")"

if [ "$before" = "$after" ]; then
  ok "second run left every assembled file unchanged"
else
  bad "second run changed assembled output"
fi

# ── 9. Tooling contract ──────────────────────────────────────────────
# The issue-context tools are what every agent run is gated on, so their
# shape is part of the contract CI enforces, not a nice-to-have.
echo "tooling contract"
if python3 -c "import json; json.load(open('schemas/issue-context.schema.json'))" 2>/dev/null; then
  ok "issue-context.schema.json parses"
else
  bad "issue-context.schema.json is not valid JSON"
fi

for f in bin/ctx bin/mention bin/post-comment \
         bin/orch-reconcile bin/plan-intake bin/gate-bypass bin/prod-approve \
         bin/third-party-review bin/mc \
         hooks/guard-mention.sh hooks/require-context.sh; do
  if [ "$HAVE_GIT" = 1 ]; then
    if git ls-files -s -- "$f" 2>/dev/null | grep -q '^100755'; then
      ok "$f tracked as executable"
    else
      bad "$f not tracked as executable (chmod +x and commit)"
    fi
  else
    [ -x "$f" ] && ok "$f executable on disk" || bad "$f not executable on disk"
  fi

  if bash -n "$f" 2>/dev/null; then
    ok "bash -n $f"
  else
    bad "bash -n $f reported errors"
  fi
done

# The harness has to run on whatever `python3` a stripped PATH resolves to —
# that is the system interpreter, which on this machine is 3.9. A f-string
# that only 3.12 can parse is a crash for every agent run, not a style note.
SYS_PY="$(PATH=/usr/bin:/bin:/usr/sbin:/sbin; command -v python3 || true)"
if [ -n "$SYS_PY" ]; then
  if "$SYS_PY" -c 'import py_compile,sys
from pathlib import Path
bad=[]
for root in ("gates","tools","bin","hooks","scripts"):
    for p in sorted(Path(root).rglob("*.py")):
        if "__pycache__" in str(p): continue
        try: py_compile.compile(str(p), doraise=True)
        except Exception as e: bad.append(f"{p}: {e}")
sys.exit(1 if bad else 0)
' 2>/dev/null; then
    ok "every python file compiles on the system interpreter ($("$SYS_PY" -c 'import sys;print(sys.version.split()[0])'))"
  else
    bad "a python file does not compile on the system interpreter — stripped-PATH runs will crash"
  fi
else
  note "no system python3 on a stripped PATH; skipped the interpreter check"
fi

if python3 -I -m py_compile bin/ctx.py bin/mention.py \
     bin/orch_reconcile.py bin/plan_intake.py 2>/dev/null; then
  ok "ctx.py / mention.py / orch_reconcile.py / plan_intake.py compile"
else
  bad "ctx.py, mention.py, orch_reconcile.py or plan_intake.py does not compile"
fi

# sync-agents.py is repo-side rollout tooling. It is deliberately NOT shipped
# to the workspaces root — an agent that could rewrite its own instructions is
# not a gate — but it still has to parse and import cleanly.
if python3 -I -m py_compile scripts/sync-agents.py 2>/dev/null; then
  ok "scripts/sync-agents.py compiles"
else
  bad "scripts/sync-agents.py does not compile"
fi

# Every agent template must parse, name a sibling instructions file, and every
# squad must reference agents that exist. Checked offline so CI enforces it
# without a multica login; --dry-run is the version that talks to the server.
SYNC_OUT="$(mktemp)"; SYNC_ERR="$(mktemp)"
if python3 -I scripts/sync-agents.py --check-only >"$SYNC_OUT" 2>"$SYNC_ERR"; then
  ok "agent templates parse ($(cat "$SYNC_OUT"))"
else
  bad "agent templates do not parse"
  while read -r line; do note "$line"; done < "$SYNC_ERR"
fi

# ── 10. Mention gate dry-run ─────────────────────────────────────────
# The gate is only worth having if it blocks the thing it claims to block and
# lets everything else through. Feed it real PreToolUse payloads and assert
# both outcomes — a gate that denies everything is as broken as one that
# denies nothing.
echo "mention gate"
GATE=hooks/guard-mention.sh
T="$(mktemp -d)"
trap 'rm -rf "$WS" "$T"' EXIT

gate_run() {
  # $1 = payload JSON, $2 = optional body file content
  local payload="$1" body="${2-}"
  if [ -n "$body" ]; then
    printf '%s\n' "$body" > "$T/body.md"
  fi
  printf '%s' "$payload" | bash "$GATE" 2>/dev/null
}

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"multica issue comment add DEV-1 --content-file ./r.md"}}')"
if printf '%s' "$GATE_OUT" | grep -q '"permissionDecision": *"deny"'; then
  ok "denies direct multica issue comment add"
else
  bad "gate let a direct multica issue comment add through: $GATE_OUT"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"multica issue comment update DEV-1 --content-file ./r.md"}}')"
if printf '%s' "$GATE_OUT" | grep -q '"permissionDecision": *"deny"'; then
  ok "denies direct multica issue comment update"
else
  bad "gate let a direct multica issue comment update through"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"bin/post-comment DEV-1 --content-file '"$T"'/body.md"}}' 'Hello @Dev please review this')"
if printf '%s' "$GATE_OUT" | grep -q '"permissionDecision": *"deny"'; then
  ok "denies a bare @Name in a post-comment body"
else
  bad "gate let a bare @Name through: $GATE_OUT"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"bin/post-comment DEV-1 --content-file '"$T"'/body.md"}}' 'Please see [@Dev](mention://agent/00000000-0000-0000-0000-000000000000) for this')"
if [ -z "$GATE_OUT" ]; then
  ok "allows a well-formed mention in a post-comment body"
else
  bad "gate denied a well-formed mention: $GATE_OUT"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"ls -la && git status"}}')"
if [ -z "$GATE_OUT" ]; then
  ok "allows an unrelated Bash command"
else
  bad "gate denied an unrelated Bash command: $GATE_OUT"
fi

# A read is not a licence. `multica issue comment list` is the same CLI that
# can create records, so it goes through bin/mc like everything else.
GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"bin/mc comment-list DEV-1"}}')"
if [ -z "$GATE_OUT" ]; then
  ok "allows a read-only comment list through bin/mc"
else
  bad "gate denied bin/mc comment-list: $GATE_OUT"
fi

GATE_OUT="$(gate_run 'not json at all')"
if [ -z "$GATE_OUT" ]; then
  ok "fails open on unreadable hook input"
else
  bad "gate denied on unreadable input: $GATE_OUT"
fi

# A gate that can hang is worse than no gate: with onFailure:"block" a stuck
# stdin would deny every Bash call in the session. Assert the bounded read.
(
  printf '{"tool_name":"Bash","tool_input":{"command":"ls"}}'
  sleep 20
) | bash "$GATE" >/dev/null 2>&1 &
GATE_PID=$!
sleep 4
if kill -0 "$GATE_PID" 2>/dev/null; then
  bad "guard-mention.sh hangs on an open stdin (would deny every Bash call)"
  kill "$GATE_PID" 2>/dev/null || true
else
  ok "guard-mention.sh returns without waiting for EOF"
fi
wait "$GATE_PID" 2>/dev/null || true

(
  printf '{"hook_event_name":"Stop"}'
  sleep 20
) | bash hooks/require-context.sh >/dev/null 2>&1 &
STOP_PID=$!
sleep 4
if kill -0 "$STOP_PID" 2>/dev/null; then
  bad "require-context.sh hangs on an open stdin"
  kill "$STOP_PID" 2>/dev/null || true
else
  ok "require-context.sh returns without waiting for EOF"
fi
wait "$STOP_PID" 2>/dev/null || true

# Stop gate: no Multica task-context marker means not a Multica issue run.
STOP_OUT="$(printf '{"tool_name":"Stop"}' | bash hooks/require-context.sh 2>/dev/null; echo "exit=$?")"
case "$STOP_OUT" in
  *exit=0) ok "Stop gate allows a run with no task-context marker" ;;
  *)       bad "Stop gate blocked a non-Multica run: $STOP_OUT" ;;
esac

# ── 11. Context memory behaviour ─────────────────────────────────────
# Same guarantees the acceptance list names: schema-enforced writes, per-agent
# isolation, comment pointers, and no torn file under concurrent writers.
echo "context memory"
CTXD="$T/ctx"
mkdir -p "$CTXD"
export QUANT_CONTEXT_DIR="$CTXD"
CTX=bin/ctx

if "$CTX" init DEV-1 --id 00000000-0000-0000-0000-000000000001 \
    --title "Gate smoke" --agent intake >/dev/null 2>&1; then
  ok "ctx init creates the context file"
else
  bad "ctx init failed"
fi

"$CTX" decision DEV-1 --by intake --decision "use the single comment path" \
    --comment 00000000-0000-0000-0000-0000000000aa >/dev/null 2>&1 \
  && ok "ctx decision records a comment pointer" || bad "ctx decision failed"

"$CTX" note DEV-1 --agent dev --text "reproduced on main" \
    --comment 00000000-0000-0000-0000-0000000000bb >/dev/null 2>&1 \
  && ok "ctx note writes into an agent section" || bad "ctx note failed"

"$CTX" note DEV-1 --agent test --text "independent note" >/dev/null 2>&1 \
  && ok "ctx note writes a second agent section" || bad "ctx note (second agent) failed"

if "$CTX" validate DEV-1 >/dev/null 2>&1; then
  ok "ctx validate accepts the file it just wrote"
else
  bad "ctx validate rejected its own output"
fi

# Agents must not be able to scribble on each other's sections.
DEV_SECTIONS="$(python3 -I -c '
import json,sys
d=json.load(open(sys.argv[1]))
print(len(d["agents"]["dev"]["notes"]), len(d["agents"]["test"]["notes"]))
' "$CTXD/DEV-1.json" 2>/dev/null || echo "0 0")"
if [ "$DEV_SECTIONS" = "1 1" ]; then
  ok "agent sections stay independent"
else
  bad "agent sections leaked (expected '1 1', got '$DEV_SECTIONS')"
fi

# Comment pointers must survive the round trip.
if python3 -I -c '
import json,sys
d=json.load(open(sys.argv[1]))
assert d["shared"]["decisions"][0]["comment"].endswith("00aa"), "decision pointer lost"
assert d["agents"]["dev"]["notes"][0]["comment"].endswith("00bb"), "note pointer lost"
' "$CTXD/DEV-1.json" 2>/dev/null; then
  ok "comment pointers survive the round trip"
else
  bad "comment pointers did not survive the round trip"
fi

# Unknown fields are schema violations, not silent extras. Restore the file
# afterwards: a later `ctx validate` with no argument scans the whole
# directory, and a test that leaves corruption behind makes that scan a lie.
cp "$CTXD/DEV-1.json" "$CTXD/DEV-1.json.good"
python3 -I -c '
import json
p="'"$CTXD"'/DEV-1.json"
d=json.load(open(p))
d["rogue_field"] = 1
json.dump(d, open(p,"w"))
' 2>/dev/null
if "$CTX" validate DEV-1 >/dev/null 2>&1; then
  bad "ctx validate accepted an unknown field"
else
  ok "ctx validate rejects unknown fields"
fi
mv "$CTXD/DEV-1.json.good" "$CTXD/DEV-1.json"

# Concurrent writers must not tear the file or drop an entry.
"$CTX" init DEV-2 --id 00000000-0000-0000-0000-000000000002 --agent intake >/dev/null 2>&1
"$CTX" note DEV-2 --agent dev  --text "writer A" >/dev/null 2>&1 &
P1=$!
"$CTX" note DEV-2 --agent test --text "writer B" >/dev/null 2>&1 &
P2=$!
wait "$P1" "$P2" 2>/dev/null || true

CONC="$(python3 -I -c '
import json,sys
d=json.load(open(sys.argv[1]))
print(len(d["log"]) + len(d["agents"]["dev"]["notes"]) + len(d["agents"]["test"]["notes"]))
' "$CTXD/DEV-2.json" 2>/dev/null || echo 0)"
if [ "$CONC" -ge 3 ]; then
  ok "concurrent writers: file intact, no entry lost"
else
  bad "concurrent writers lost data (count=$CONC)"
fi

if "$CTX" validate DEV-2 >/dev/null 2>&1; then
  ok "context still valid after concurrent writes"
else
  bad "context corrupt after concurrent writes"
fi

# The context directory also holds index.json and roster.json. `ctx validate`
# with no argument must scan only issue documents — a false FAIL on the roster
# trains everyone to ignore validate output.
printf '{"fetched_at": 0, "agents": [], "squads": []}\n' > "$CTXD/roster.json"
printf '{"00000000-0000-0000-0000-000000000001": "DEV-1"}\n' > "$CTXD/index.json"
if "$CTX" validate >/dev/null 2>&1; then
  ok "ctx validate ignores roster.json / index.json"
else
  bad "ctx validate treats tool state as an issue document"
  # Diagnostic: prints what `ctx validate` said so the failure is debuggable.
  # Under `set -euo pipefail` a producer that exits non-zero -- exactly what a
  # failing validate does -- aborted the whole script here, so the one command
  # meant to explain a `bad` could stop every later section and the
  # `verify: FAILED` summary from ever printing. `|| true` at the tail covers
  # the pipeline as a whole.
  "$CTX" validate 2>&1 | while read -r line; do note "$line"; done || true
fi

# Three-layer ctx: structured is derived (zero LLM), summary is judgement and
# capped, recent is a rolling window. The caps are not decoration — a context
# that grows without bound is the thing this replaces.
"$CTX" init DEV-3 --id 00000000-0000-0000-0000-000000000003 --agent intake >/dev/null 2>&1

# distill: facts come from the trace, never from an agent's typing. The trace
# owns the event-shaped ones; issue metadata owns the issue-shaped ones.
T3="$T/ctx-trace"
mkdir -p "$T3/.multica/task"
python3 -I tools/trace_writer.py emit --workspace "$T3" --phase P2 \
  --actor dev --action code_changed --data '{"issue_key":"K","files":["a.py"],"diff_stat":"a.py | 2 +"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$T3" --phase P3 \
  --actor dev --action test_run --data '{"issue_key":"K","cmd":"pytest","exit_code":0,"log_path":"task/t.log","test_count":1,"failed_count":0}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$T3" --phase P4 \
  --actor dev --action pr_created --data '{"issue_key":"K","url":"https://github.com/o/r/pull/9","target_branch":"feat/x","source_branch":"feat","sha":"abc"}' >/dev/null 2>&1
printf '{"pr_url":"https://github.com/o/r/pull/4"}\n' > "$T/meta.json"
if "$CTX" distill DEV-3 --trace "$T3/.multica/task/execution_trace.jsonl" --metadata "$T/meta.json" >/dev/null 2>&1; then
  ok "ctx distill writes the structured layer"
else
  bad "ctx distill failed"
fi
if python3 -I -c '
import json,sys
s=json.load(open(sys.argv[1])).get("structured") or {}
assert s.get("event_count") == 3, "event_count"
assert s.get("mr_url","").endswith("/pull/9"), "mr_url from trace"
assert s.get("mr_target_branch") == "feat/x", "mr_target_branch"
assert (s.get("last_test") or {}).get("exit_code") == 0, "last_test"
assert s.get("pr_url","").endswith("/pull/4"), "pr_url from metadata"
' "$CTXD/DEV-3.json" 2>/dev/null; then
  ok "ctx distill derives facts from the trace and metadata"
else
  bad "ctx distill did not derive the expected facts"
  "$CTX" get DEV-3 2>&1 | python3 -I -c 'import json,sys; print(json.dumps(json.load(sys.stdin).get("structured"), indent=2, default=str))' 2>/dev/null | while read -r l; do note "$l"; done
fi

# summary: a per-agent slot is judgement, and it is capped.
LONGJ="the root cause is a race in the writer and the fix is a lock around the replace call and we should also add a regression test for it"
"$CTX" summary DEV-3 --agent dev --text "$LONGJ" >/dev/null 2>&1 \
  && ok "ctx summary writes an agent slot" || bad "ctx summary failed"
SLOTLEN="$(python3 -I -c '
import json,sys
print(len(((json.load(open(sys.argv[1])).get("summary") or {}).get("per_agent") or {}).get("dev") or ""))
' "$CTXD/DEV-3.json" 2>/dev/null || echo 0)"
if [ "$SLOTLEN" -le 80 ] && [ "$SLOTLEN" -gt 0 ]; then
  ok "ctx summary slot is capped at 80 chars (got $SLOTLEN)"
else
  bad "ctx summary slot not capped (got $SLOTLEN)"
fi

# recent: human rows outlive agent rows, and the window itself is bounded.
i=0
while [ $i -lt 12 ]; do
  "$CTX" recent DEV-3 --author agent-$i --text "agent row $i" >/dev/null 2>&1
  i=$((i + 1))
done
"$CTX" recent DEV-3 --author human --human --text "human said keep going" >/dev/null 2>&1
RC="$(python3 -I -c '
import json,sys
rows=((json.load(open(sys.argv[1])).get("recent_comments") or {}).get("comments") or [])
humans=sum(1 for r in rows if r.get("human"))
print(len(rows), humans)
' "$CTXD/DEV-3.json" 2>/dev/null || echo "0 0")"
set -- $RC
if [ "$1" -le 8 ] && [ "$2" -eq 1 ]; then
  ok "ctx recent window is bounded and keeps the human row (rows=$1 humans=$2)"
else
  bad "ctx recent window wrong: rows=$1 humans=$2 (want <=8 rows and the human kept)"
fi

# brief: the condensed view a wake should read instead of the comment history.
if "$CTX" brief DEV-3 >/dev/null 2>&1; then
  ok "ctx brief renders the condensed view"
else
  bad "ctx brief failed"
fi

# Notes roll too: 14 notes in, 10 out. A section that only grows is the bug.
i=0
while [ $i -lt 14 ]; do
  "$CTX" note DEV-3 --agent dev --text "note number $i" >/dev/null 2>&1
  i=$((i + 1))
done
NNOTES="$(python3 -I -c '
import json,sys
print(len(((json.load(open(sys.argv[1])).get("agents") or {}).get("dev") or {}).get("notes") or []))
' "$CTXD/DEV-3.json" 2>/dev/null || echo 0)"
if [ "$NNOTES" -eq 10 ]; then
  ok "ctx notes roll to 10 per agent (got $NNOTES)"
else
  bad "ctx notes did not roll (got $NNOTES, want 10)"
fi

# The caps are schema-valid: a document they touched still validates.
if "$CTX" validate DEV-3 >/dev/null 2>&1; then
  ok "ctx still validates after the caps applied"
else
  bad "ctx validate rejects a capped document"
  "$CTX" validate DEV-3 2>&1 | while read -r l; do note "$l"; done
fi

unset QUANT_CONTEXT_DIR

# --- L: the bound is a contract, not a writer-side habit --------------------
# `enforce_caps` truncates on write, so the file stays small. But `ctx validate`
# is the only check on a HAND-EDITED context, and `_validate` implements
# `minItems` and never `maxItems` -- so the schema cannot express a ceiling and
# an unbounded document passes. Two bounds, and the one that matters for
# hand-edits is the one that was missing.
L_PY="$(mktemp)"
cat > "$L_PY" <<'LPY'
import sys, json, copy
sys.path.insert(0, ".")
from bin import ctx

bad = []

def want(label, ok, detail=""):
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s %s" % (label, detail))

def base():
    # Built to satisfy every required field the schema names, so a refusal can
    # only mean the bound under test. A fixture that goes red for "missing
    # required field" proves nothing about the ceiling it is named after.
    return {
        "version": 1,
        "issue": {"key": "QUANT-1", "id": "QUANT-1", "title": "t",
                  "created_at": "2026-01-01T00:00:00Z",
                  "updated_at": "2026-01-01T00:00:00Z"},
        "shared": {"goal": "g", "acceptance": [], "constraints": [],
                   "decisions": [], "artifacts": []},
        "agents": {"dev": {"role": "dev", "state": "in_progress", "notes": []}},
        "log": [],
    }

def check(label, mutate, should="refuse"):
    doc = base()
    mutate(doc)
    try:
        ctx.validate_doc(doc)
        refused = False
        err = ""
    except ctx.CtxError as e:
        refused = True
        err = str(e).replace("\n", " ")[:150]
    if should == "refuse":
        want("validate refuses " + label, refused, err)
    else:
        want("validate accepts " + label, not refused, err)

# _validate implements minItems but not maxItems, so no array ceiling could be
# expressed at all. This is the primitive the rest of these sit on.
def setitem(doc, path, val):
    node = doc
    for p in path[:-1]:
        node = node[p]
    node[path[-1]] = val

check("recent_comments over its rolling window",
      lambda d: setitem(d, ["recent_comments"], {"comments": [
          {"at": "2026-01-01T00:00:00Z", "author": "a", "human": False,
           "comment": "c", "content": "x"} for _ in range(50)]}))


check("notes over 10 per agent",
      lambda d: d["agents"]["dev"].update({"notes": [
          {"at": "2026-01-01T00:00:00Z", "text": "n"} for _ in range(50)]}))

check("a note over 400 chars",
      lambda d: d["agents"]["dev"].update({"notes": [
          {"at": "2026-01-01T00:00:00Z", "text": "t" * 5000}]}))

check("log entries over the roll",
      lambda d: d.update({"log": [
          {"at": "2026-01-01T00:00:00Z", "agent": "dev", "action": "updated",
           "summary": "s"} for _ in range(5000)]}))

check("a log summary with no bound",
      lambda d: d.update({"log": [
          {"at": "2026-01-01T00:00:00Z", "agent": "dev", "action": "updated",
           "summary": "s" * 50000}]}))

check("human_decisions over the roll",
      lambda d: d.update({"summary": {"human_decisions": [
          {"at": "2026-01-01T00:00:00Z", "text": "d"} for _ in range(50)]}}))

check("a human decision with unbounded text",
      lambda d: d.update({"summary": {"human_decisions": [
          {"at": "2026-01-01T00:00:00Z", "text": "d" * 50000}]}}))

# #165 per_agent keys are unconstrained while agents keys are not. A typo'd
# slot name validates and G17 then cannot find summary.per_agent[actor] --
# the agent wrote judgement and the gate reports it missing.
check("a malformed per_agent slot name",
      lambda d: d.update({"summary": {"per_agent": {"bad name!": "v"}}}))

check("a malformed agent key",
      lambda d: d.update({"agents": {"bad name!": {"role": "dev"}}}))

# #214 `format: date-time` is an annotation this validator ignores. The writer
# emits %Y-%m-%dT%H:%M:%SZ; a fabricated value passes, and ctx brief sorts
# recent_comments by the at STRING, so a bad one silently reorders the window.
check("a fabricated created_at",
      lambda d: d["issue"].update({"created_at": "whenever"}))
check("a fabricated log timestamp",
      lambda d: d.update({"log": [
          {"at": "not-a-time", "agent": "dev", "action": "updated",
           "summary": "s"}]}))

# Positive controls: a document the writer itself produces must stay valid.
good = base()
good["recent_comments"] = {"comments": [
    {"at": "2026-01-01T00:00:00Z", "author": "a", "human": False,
     "comment": "c", "content": "x"} for _ in range(8)]}
good["agents"]["dev"]["notes"] = [
    {"at": "2026-01-01T00:00:00Z", "text": "n"} for _ in range(10)]
good["log"] = [{"at": "2026-01-01T00:00:00Z", "agent": "dev",
                "action": "updated", "summary": "s"} for _ in range(50)]
good["summary"] = {"human_decisions": [
    {"at": "2026-01-01T00:00:00Z", "text": "d"} for _ in range(5)]}
try:
    ctx.validate_doc(good)
    want("validate accepts a document at exactly the caps", True)
except ctx.CtxError as e:
    want("validate accepts a document at exactly the caps", False,
         str(e).replace("\n", " ")[:150])

# The caps live in two places -- `bin/ctx.py`'s constants and the schema's
# maxItems/maxLength -- because a JSON file cannot import Python. That is
# acceptable only while something refuses the drift; without this, changing
# MAX_NOTE_CHARS silently leaves `ctx validate` enforcing the old number.

# enforce_caps must roll what the schema bounds. A write that truncates and
# then validates has to land inside the contract -- and a roll that lost
# content must raise `stale`, the same signal the other caps use.
big = base()
big["recent_comments"] = {"comments": [
    {"at": "2026-01-01T00:00:00Z", "author": "a", "human": False,
     "comment": "c", "content": "x"} for _ in range(50)]}
big["agents"]["dev"]["notes"] = [
    {"at": "2026-01-01T00:00:00Z", "text": "t" * 5000} for _ in range(50)]
big["log"] = [{"at": "2026-01-01T00:00:00Z", "agent": "dev",
               "action": "updated", "summary": "s" * 50000} for _ in range(5000)]
big["summary"] = {"human_decisions": [
    {"at": "2026-01-01T00:00:00Z", "text": "d" * 50000} for _ in range(50)]}
capped = ctx.enforce_caps(copy.deepcopy(big))
want("enforce_caps rolls log",
     len(capped.get("log", [])) <= 50, "got %d" % len(capped.get("log", [])))
want("enforce_caps caps a log summary",
     all(len(e.get("summary") or "") <= 200 for e in capped.get("log", [])),
     "got %s" % [len(e.get("summary") or "") for e in capped.get("log", [])][:3])
want("enforce_caps rolls human_decisions",
     len((capped.get("summary") or {}).get("human_decisions") or []) <= 5,
     "got %d" % len((capped.get("summary") or {}).get("human_decisions") or []))
want("enforce_caps caps human_decisions text",
     all(len(e.get("text") or "") <= 500
         for e in (capped.get("summary") or {}).get("human_decisions") or []))
want("enforce_caps sets stale when a roll lost content",
     bool((capped.get("summary") or {}).get("stale")))

# And after the roll the document must be schema-valid -- that is the whole
# point of the two agreeing.
try:
    ctx.validate_doc(capped)
    want("a capped document is schema-valid", True)
except ctx.CtxError as e:
    want("a capped document is schema-valid", False,
         str(e).replace("\n", " ")[:150])

print("L problems: %d" % len(bad))
for b in bad:
    print("  " + b)
sys.exit(1 if bad else 0)
LPY
if LOUT="$(python3 -I "$L_PY" 2>&1)"; then
  ok "context caps are a contract the validator enforces"
else
  bad "context caps: $LOUT"


fi
rm -f "$L_PY"

DRC_PY="$(mktemp)"
cat > "$DRC_PY" <<'DRCPY'
import json, sys
sys.path.insert(0, ".")
from bin import ctx

bad = []
def want(label, got, expected):
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s: schema=%r const=%r" % (label, got, expected))

P = json.load(open("schemas/issue-context.schema.json"))["properties"]
pairs = [
    ("recent_comments.comments.maxItems",
     P["recent_comments"]["properties"]["comments"].get("maxItems"), ctx.MAX_RECENT_COMMENTS),
    ("recent_comments.content.maxLength",
     P["recent_comments"]["properties"]["comments"]["items"]["properties"]["content"].get("maxLength"),
     ctx.MAX_RECENT_CHARS),
    ("agents.notes.maxItems",
     P["agents"]["additionalProperties"]["properties"]["notes"].get("maxItems"),
     ctx.MAX_NOTES_PER_AGENT),
    ("agents.notes.text.maxLength",
     P["agents"]["additionalProperties"]["properties"]["notes"]["items"]["properties"]["text"].get("maxLength"),
     ctx.MAX_NOTE_CHARS),
    ("log.maxItems", P["log"].get("maxItems"), ctx.MAX_LOG_ENTRIES),
    ("log.summary.maxLength",
     P["log"]["items"]["properties"]["summary"].get("maxLength"), ctx.MAX_LOG_SUMMARY_CHARS),
    ("human_decisions.maxItems",
     P["summary"]["properties"]["human_decisions"].get("maxItems"), ctx.MAX_HUMAN_DECISIONS),
    ("human_decisions.text.maxLength",
     P["summary"]["properties"]["human_decisions"]["items"]["properties"]["text"].get("maxLength"),
     ctx.MAX_HUMAN_DECISION_CHARS),
    ("summary.global.maxLength",
     P["summary"]["properties"]["global"].get("maxLength"), ctx.MAX_GLOBAL_SUMMARY_CHARS),
    ("summary.per_agent.maxLength",
     P["summary"]["properties"]["per_agent"]["additionalProperties"].get("maxLength"),
     ctx.MAX_SUMMARY_CHARS),
]
for label, got, expected in pairs:
    want("cap " + label, got, expected)

print("cap drift: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
DRCPY
if DROUT="$(python3 -I "$DRC_PY" 2>&1)"; then
  ok "the schema's caps match bin/ctx.py's constants"
else
  bad "cap drift: $DROUT"
fi
rm -f "$DRC_PY"

unset QUANT_CONTEXT_DIR

# ── 12. Delegation fan-out, /note, hook trace ─────────────────────────
# Multica's pending-task dedup is thread-scoped, so it will not stop one
# comment carrying two mentions from running two agents in parallel. The gate
# belongs here, and it must work offline — a gate that needs a login is a gate
# that is not there when the network is not.
echo "delegation gate"
MT=bin/mention
PC=bin/post-comment
GT="$T/gate"
mkdir -p "$GT"
export QUANT_CONTEXT_DIR="$GT/ctx"
mkdir -p "$QUANT_CONTEXT_DIR"

# A cached roster, so identity can be checked offline. `--delegate` names a
# target; whether that name is the agent the body will wake is a fact about the
# roster, not about the label the author typed next to the UUID.
cat > "$QUANT_CONTEXT_DIR/roster.json" <<'ROSTER'
{
  "fetched_at": 1,
  "agents": [
    {"name": "Dev",  "id": "e22daaff-17f7-4cde-b61c-0cdb5d90cba8", "archived": false},
    {"name": "Test", "id": "2ddfc130-348a-4d96-b05f-83b124779a6d", "archived": false}
  ],
  "squads": []
}
ROSTER

targets() { printf '%s\n' "$2" > "$GT/b.md"; "$MT" targets "$GT/b.md" 2>/dev/null; }

T1="$(targets x 'go [@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8) please')"
if [ "$(printf '%s' "$T1" | grep -c .)" -eq 1 ] && printf '%s' "$T1" | grep -q $'^agent\te22daaff'; then
  ok "targets: one agent mention extracted"
else
  bad "targets: expected 1 agent row, got: $T1"
fi

T2="$(targets x '[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8) and [@Test](mention://agent/2ddfc130-348a-4d96-b05f-83b124779a6d)')"
if [ "$(printf '%s' "$T2" | grep -c .)" -eq 2 ]; then
  ok "targets: two agent mentions extracted"
else
  bad "targets: expected 2 rows, got: $T2"
fi

T3="$(targets x 'see [X](mention://issue/00000000-0000-0000-0000-000000000001) and [Y](mention://project/00000000-0000-0000-0000-000000000002)')"
if [ -z "$T3" ]; then
  ok "targets: inert issue/project links are not delegation targets"
else
  bad "targets: counted an inert link as a target: $T3"
fi

# Each refusal asserts on the *reason*, not just a non-zero exit. Without
# `--dry-run` and without a message check, a body that got past the policy
# gates failed later with "multica CLI not found" and the fixture called that
# a policy refusal. Exit codes alone cannot tell the two apart.
pc_refuses() {  # pc_refuses <expected-substring> <args...>
  local want="$1"; shift
  local out rc=0
  out="$("$PC" DEV-X "$@" --agent probe --dry-run 2>&1)" || rc=$?
  if [ "$rc" -eq 0 ]; then
    bad "post-comment accepted: $*"
    return
  fi
  case "$out" in
    *"$want"*) ok "post-comment refuses: $want" ;;
    *) bad "post-comment refused $* for the wrong reason: $(printf '%s' "$out" | tr '\n' ' ' | head -c 120)" ;;
  esac
}

printf '[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8) and [@Test](mention://agent/2ddfc130-348a-4d96-b05f-83b124779a6d)\n' > "$GT/fan.md"
pc_refuses "Delegate one task to one agent" --content-file "$GT/fan.md"

printf '[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8)\n' > "$GT/one.md"
pc_refuses "but --delegate names" --content-file "$GT/one.md" --delegate Test
pc_refuses "mutually exclusive" --content-file "$GT/one.md" --note --delegate Dev

# /note is what makes a comment inert. Assert the prefix lands as the body's
# first token — isNoteComment matches on the first whitespace-delimited token,
# so a prefix buried in the text would leave the mentions live.
printf 'body text\n' > "$GT/n.md"
NOTE_OUT="$("$PC" DEV-X --content-file "$GT/n.md" --agent probe --note --dry-run 2>&1 || true)"
FIRST="$(printf '%s\n' "$NOTE_OUT" | awk '/^    \| /{sub(/^    \| /,""); print; exit}' | awk '{print $1}')"
if [ "$FIRST" = "/note" ]; then
  ok "/note lands as the first token of the body"
else
  bad "/note is not the first token (got '$FIRST') in: $NOTE_OUT"
fi
if printf '%s' "$NOTE_OUT" | grep -q 'note: yes'; then
  ok "/note comment is marked as triggering nobody"
else
  bad "/note dry-run lost the note marker"
fi

# A well-formed single delegation must pass the same gates.
if "$PC" DEV-X --content-file "$GT/one.md" --agent probe --delegate Dev --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts a single matching delegation"
else
  bad "post-comment refused a well-formed single delegation"
fi

# --- #88: a delegation is keyed on identity, not on a display label -----
# Multica wakes the UUID. A label is decoration: `[@Dev](mention://agent/<other>)`
# with `--delegate Dev` would record Dev and run <other>.
# #88 --delegate keys on the display name while Multica wakes the UUID.
# `[@Dev](mention://agent/<someone-else>)` with `--delegate Dev` is accepted,
# and the work goes to someone else under Dev's name in the record.
printf '[Dev](mention://agent/11111111-1111-4111-8111-111111111111)\n' > "$GT/wrong-uuid.md"
# keep the [@ form the real bodies use
printf '[@Dev](mention://agent/11111111-1111-4111-8111-111111111111)\n' > "$GT/wrong-uuid.md"
if "$PC" DEV-X --content-file "$GT/wrong-uuid.md" --agent probe --delegate Dev --dry-run >/dev/null 2>&1; then
  bad "post-comment accepted a delegation whose UUID is not the named agent"
else
  ok "post-comment refuses a delegation whose UUID is not the named agent"
fi

# The inverse: naming the target by its UUID is the precise form and must work.
if "$PC" DEV-X --content-file "$GT/one.md" --agent probe \
     --delegate e22daaff-17f7-4cde-b61c-0cdb5d90cba8 --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts a delegation named by UUID"
else
  bad "post-comment refused a delegation named by its UUID"
fi

# A name the roster does not know cannot be verified against any UUID. That is
# not a pass -- it is the exact state in which the wrong agent gets the work.
printf '[@Ghost](mention://agent/33333333-3333-4333-8333-333333333333)\n' > "$GT/ghost.md"
if "$PC" DEV-X --content-file "$GT/ghost.md" --agent probe --delegate Ghost --dry-run >/dev/null 2>&1; then
  bad "post-comment accepted a delegation to a name it cannot resolve"
else
  ok "post-comment refuses a delegation to an unresolvable name"
fi

# --- #102/#191: the override says which gate, and --agent is checked first --
OVR_PY="$(mktemp)"
cat > "$OVR_PY" <<'OVRPY'
import re
from pathlib import Path

bad = []
def want(label, ok, detail=""):
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s %s" % (label, detail))

pc = Path("bin/post-comment").read_text(encoding="utf-8")

# #191 -- `--agent` reaches `ctx log` only after the comment has posted. A
# malformed name used to leave a real comment and a trace entry the log then
# refused. Same rule as bin/ctx's AGENT_NAME_RE, checked before the post.
want("--agent is validated before the post",
     bool(re.search(r"--agent .* must match", pc)),
     "no shape check")
agent_checks = [m.start() for m in re.finditer(r"--agent .* must match", pc)]
post_at = pc.find('RESP="$("$MULTICA"')
want("--agent is validated before the comment is posted",
     all(i < post_at for i in agent_checks),
     "the check sits after the post")

# #102 -- the override record must name the gate that was bent. Four checks
# take --force: the 结论 shape (two directions), the role size cap, and the
# language rule. `role:sizeB` cannot answer "which one".
want("the override record carries a gate name",
     "OVERRIDDEN" in pc and re.search(r'--value "\$\{OVERRIDDEN', pc),
     "the record still stores only role:size")
for gate in ("shape:terminal-without-conclusion",
             "shape:conclusion-on-intermediate",
             "size:",
             "language:"):
    want("the override names %r" % gate, gate in pc, "not recorded")

# And every --force escape must feed OVERRIDDEN -- an override that records
# nothing is the silent one.
force_sites = len(re.findall(r'if \[ "\$FORCE" -eq 1 \]', pc))
recorded = len(re.findall(r'OVERRIDDEN="\$\{OVERRIDDEN', pc))
want("every force escape feeds the record",
     recorded >= 4 and recorded >= force_sites - 1,
     "%d force branches, %d record" % (force_sites, recorded))

print("override/agent problems: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
OVRPY
if OVROUT="$(python3 -I "$OVR_PY" 2>&1)"; then
  ok "the override record names the gate, and --agent is checked before the post"
else
  bad "override/agent: $OVROUT"
fi
rm -f "$OVR_PY"

# --- the four the review left open ---------------------------------------
# #143/#147: a hint is a remedy, and a remedy an agent cannot copy from its
#   per-run workdir is not a remedy. `python3 tools/trace_writer.py` and
#   `bin/mc` resolve against the workdir, which holds neither. verify.sh runs
#   at the repo root, so CI is blind to it.
# #130: `evidence` falls back to `evidence_path`, and the anchor check then
#   greps the PATH STRING. A real infra escalation pointing at a log is
#   refused because "task/infra.log" contains no "Traceback".
# #167: `_HARNESS_PATH_LEFTOVER_RE = _HARNESS_PATH_RE` -- the guard is the
#   rewrite pattern's own alias, so after `re.sub` it can never match. And
#   `./bin/ctx` / `foo/bin/ctx` are deliberately not rewritten (idempotency),
#   so they reach Multica as relative paths with no error at all.
LEFT_PY="$(mktemp)"
cat > "$LEFT_PY" <<'LPY'
import importlib.util, inspect, re, sys
from pathlib import Path

sys.path.insert(0, ".")
spec = importlib.util.spec_from_file_location("sync", "scripts/sync-agents.py")
sync = importlib.util.module_from_spec(spec); spec.loader.exec_module(sync)
from gates import g13_blocked_reason as g13

bad = []
def want(label, ok, detail=""):
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s %s" % (label, detail))

# #143 / #147 -- the remedy text an agent sees is the `hint=`, not the
# docstring. A comment naming `bin/mc` is prose about the tool; a hint is a
# command somebody is meant to copy into a per-run workdir that holds no bin/.
for path, label in [
    ("gates/g24_finalize_monopoly.py", "g24"),
    ("gates/g28_roadmap_advanced.py", "g28"),
]:
    text = Path(path).read_text(encoding="utf-8")
    # Only what the agent is told to run: the `hint=` argument. A docstring
    # naming `bin/mc` is prose about the tool; a hint is a command somebody
    # copies into a per-run workdir that holds no bin/.
    remedy = " ".join(
        m.group(2) or m.group(3) or ""
        for m in re.finditer(r"hint=\s*(?:\"\"\"(.*?)\"\"\"|'(.*?)'|\"(.*?)\")", text, re.S)
    )
    bare = re.findall(r"(?<!HARNESS_ROOT/)\b(?:python3\s+)?((?:tools|bin|gates|rules)/[\w./-]+)", remedy)
    want("%s remedy names an absolute harness path" % label,
         not bare, "bare relative path(s) %r" % bare[:4])

# #130 -- an escalation that cites a log file must be judged on the log
logf = Path("task")  # placeholder; the fixture writes one below
want("g13 reads the file an evidence_path names",
     "evidence_path" in inspect.getsource(g13.check)
     and ("read_text" in inspect.getsource(g13.check)
          or "open(" in inspect.getsource(g13.check)
          or "_read_evidence" in inspect.getsource(g13)),
     "the path string is graded, never the file it names")

# #167 -- the leftover guard must be its own pattern
src = Path("scripts/sync-agents.py").read_text(encoding="utf-8")
m = re.search(r"_HARNESS_PATH_LEFTOVER_RE\s*=\s*(.+)", src)
rhs = m.group(1).strip() if m else ""
want("the leftover guard is not the rewrite pattern",
     rhs not in ("_HARNESS_PATH_RE",),
     "_HARNESS_PATH_LEFTOVER_RE = %s" % rhs)

# The rewrite must not leave a relative harness path behind. `./bin/ctx` was
# the hole: the idempotency lookbehind refused it, so it was neither rewritten
# nor reported and sailed to Multica as a path that resolves against the
# per-run workdir and finds nothing.
for t in ["run bin/ctx log", "run ./bin/ctx log", "./gates/g01_task_type",
          "see rules/x.md", "python3 tools/trace_writer.py"]:
    rewritten = sync.rewrite_harness_paths(t)
    leaked = re.findall(r"(?<!HARNESS_ROOT/)(?:^|\s)(?:\./)?(?:bin|gates|tools|rules|schemas)/[\w./-]+", rewritten)
    want("the rewrite leaves no relative harness path: %r" % t,
         not leaked, "leaked %r (rewritten to %r)" % (leaked, rewritten))

# The guard must be able to fire at all. Testing it only on rewritten text
# proves nothing: a guard that can never fire passes every case. Give it the
# bare form directly.
want("the leftover guard fires on a bare harness path",
     sync._HARNESS_PATH_LEFTOVER_RE.search("run bin/ctx log") is not None)
want("the leftover guard fires on a ./ path",
     sync._HARNESS_PATH_LEFTOVER_RE.search("run ./bin/ctx log") is not None)
want("an already-rewritten path is not a leftover",
     sync._HARNESS_PATH_LEFTOVER_RE.search("run $HARNESS_ROOT/bin/ctx log") is None)
want("a system path is not a leftover",
     sync._HARNESS_PATH_LEFTOVER_RE.search("see /usr/bin/env") is None)
want("someone else's bin is not a leftover",
     sync._HARNESS_PATH_LEFTOVER_RE.search("use foo/bin/ctx") is None)

print("leftover/hint problems: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
LPY
if LOUT="$(python3 -I "$LEFT_PY" 2>&1)"; then
  ok "hints name absolute paths, and a relative harness path is never silent"
else
  bad "leftover/hint: $LOUT"
fi
rm -f "$LEFT_PY"

# --- the recent window: 8 rows, humans kept longer ------------------------
# The rule in rules/agent-quantities-principles.md is "≤ 8 rows, human rows
# kept longer". Splitting the budget as `humans[-5:] + agents[-3:]` reserved
# five slots for humans whether or not any human spoke, so an all-agent
# conversation kept 3 of 8 and the other 5 sat empty. The two ends of the
# file also disagreed: enforce_caps kept 8, the writer kept 3.
WIN_PY="$(mktemp)"
cat > "$WIN_PY" <<'WINPY'
import sys
sys.path.insert(0, ".")
from bin import ctx

bad = []
def want(label, got, expected):
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s: got %r, want %r" % (label, got, expected))

def rows(n_agents, n_humans):
    out = [{"at": "2026-01-01T00:00:00Z", "author": f"a{i}", "human": False,
            "comment": None, "content": "x"} for i in range(n_agents)]
    out += [{"at": "2026-01-01T00:00:01Z", "author": "h", "human": True,
             "comment": None, "content": "x"} for _ in range(n_humans)]
    return out

def window(rs):
    """The roll the writer applies, as a pure function of the rows."""
    doc = {"recent_comments": {"comments": list(rs)}}
    ctx.enforce_caps(doc)
    return doc["recent_comments"]["comments"]

want("all agent rows fill the window",
     len(window(rows(20, 0))), 8)
want("all human rows fill the window",
     len(window(rows(0, 20))), 5)
want("humans are kept and agents fill the rest",
     len(window(rows(20, 2))), 8)
want("the humans survive the roll",
     sum(1 for r in window(rows(20, 2)) if r.get("human")), 2)
want("a full human crowd is still bounded",
     sum(1 for r in window(rows(20, 20)) if r.get("human")), 5)
want("the window is never over the ceiling",
     all(len(window(rows(a, h))) <= 8
         for a in range(0, 12, 3) for h in range(0, 12, 3)), True)

# The writer's own roll must agree with enforce_caps -- one rule, one window.
want("enforce_caps keeps the most recent rows",
     [r["author"] for r in window(rows(10, 0))[-1:]], ["a9"])

print("window problems: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
WINPY
if WINOUT="$(python3 -I "$WIN_PY" 2>&1)"; then
  ok "the recent window fills all 8 slots and keeps humans longer"
else
  bad "recent window: $WINOUT"
fi
rm -f "$WIN_PY"

# --- _resolve_agent_uuid: a duplicated or archived name is not a target ----
RA_PY="$(mktemp)"
cat > "$RA_PY" <<'RAPY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("or_", "bin/orch_reconcile.py")
OR = importlib.util.module_from_spec(spec); spec.loader.exec_module(OR)

bad = []
def want(label, got, expected):
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s: got %r, want %r" % (label, got, expected))

# Stub the roster so no CLI is needed.
def with_roster(rows, fn, name):
    old = (OR.find_multica, OR.run_json)
    OR.find_multica = lambda: "multica"
    OR.run_json = lambda args: (0, rows)
    try:
        return fn(name)
    finally:
        (OR.find_multica, OR.run_json) = old

# Two live records with one name: picking the first wakes the wrong agent.
dup = [
    {"name": "Finalize", "id": "11111111-1111-4111-8111-111111111111"},
    {"name": "Finalize", "id": "22222222-2222-4222-8222-222222222222"},
]
want("a duplicated live name resolves to nothing",
     with_roster(dup, OR._resolve_agent_uuid, "Finalize"), None)

# An archived record is a record no agent runs. Waking it is a no-op that
# reads like a dispatch.
arch = [
    {"name": "Finalize", "id": "11111111-1111-4111-8111-111111111111",
     "archived_at": "2026-01-01T00:00:00Z"},
]
want("an archived record resolves to nothing",
     with_roster(arch, OR._resolve_agent_uuid, "Finalize"), None)

# One live plus one archived is one live target, and it is the live one.
mixed = [
    {"name": "Finalize", "id": "11111111-1111-4111-8111-111111111111"},
    {"name": "Finalize", "id": "22222222-2222-4222-8222-222222222222",
     "archived_at": "2026-01-01T00:00:00Z"},
]
want("a unique live name resolves",
     with_roster(mixed, OR._resolve_agent_uuid, "Finalize"),
     "11111111-1111-4111-8111-111111111111")

# An unknown name is still nothing.
want("an unknown name resolves to nothing",
     with_roster([{"name": "Dev", "id": "x"}], OR._resolve_agent_uuid, "Finalize"),
     None)

print("resolve_agent_uuid problems: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
RAPY
if RAOUT="$(python3 -I "$RA_PY" 2>&1)"; then
  ok "a duplicated or archived roster name resolves to no target"
else
  bad "orch-reconcile name resolution: $RAOUT"
fi
rm -f "$RA_PY"

# --- find_entry: a duplicated live name is ambiguous, not "whichever sorts first"
FE_PY="$(mktemp)"
cat > "$FE_PY" <<'FEPY'
import sys
sys.path.insert(0, ".")
from bin import mention as M

bad = []
def want(label, got, expected):
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s: got %r, want %r" % (label, got, expected))

dup = {"agents": [
    {"name": "Dev", "id": "11111111-1111-4111-8111-111111111111", "archived": False},
    {"name": "Dev", "id": "22222222-2222-4222-8222-222222222222", "archived": False},
], "squads": []}

# Two live records with one name is not a resolvable name. Taking the first
# means `mention agent Dev` can hand out either UUID depending on list order,
# and `post-comment --delegate Dev` then accepts a body naming the other one.
try:
    kind, entry = M.find_entry(dup, "agent", "Dev")
    want("a duplicated live name is ambiguous", None, "raised")
except M.MentionError as exc:
    want("a duplicated live name is ambiguous",
         "ambiguous" in str(exc), True)
except Exception as exc:
    want("a duplicated live name is ambiguous", None, f"MentionError, got {exc!r}")

# A unique name still resolves, exactly and case-insensitively.
one = {"agents": [
    {"name": "Dev", "id": "11111111-1111-4111-8111-111111111111", "archived": False},
], "squads": []}
kind, entry = M.find_entry(one, "agent", "Dev")
want("a unique name resolves", (kind, entry["id"]),
     ("agent", "11111111-1111-4111-8111-111111111111"))
kind, entry = M.find_entry(one, "agent", "dev")
want("a unique name resolves case-insensitively", entry["id"],
     "11111111-1111-4111-8111-111111111111")

# Archived records are already excluded; one archived and one live is not a
# duplicate, it is one live name.
mixed = {"agents": [
    {"name": "Dev", "id": "11111111-1111-4111-8111-111111111111", "archived": False},
    {"name": "Dev", "id": "22222222-2222-4222-8222-222222222222", "archived": True},
], "squads": []}
kind, entry = M.find_entry(mixed, "agent", "Dev")
want("archived plus live is one live name", entry["id"],
     "11111111-1111-4111-8111-111111111111")

print("find_entry problems: %d" % len(bad))
for b in bad:
    print("  " + b)
raise SystemExit(1 if bad else 0)
FEPY
if FEOUT="$(python3 -I "$FE_PY" 2>&1)"; then
  ok "a duplicated live roster name is ambiguous, not first-match"
else
  bad "mention find_entry: $FEOUT"
fi
rm -f "$FE_PY"

# --- K: the mention regexes ---------------------------------------------
# Two regexes, two notions of "this mention is real". `targets` hands the id
# straight to Multica; `check` decides what to strip before bare-@ detection.
# If they disagree, a body can be silent to the gate and inert to the queue.
K_PY="$(mktemp)"
cat > "$K_PY" <<'KPY'
import sys
sys.path.insert(0, ".")
from bin import mention as M

bad = []

def want(label, got, expected):
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append("%s: got %r, want %r" % (label, got, expected))

REAL = "e22daaff-17f7-4cde-b61c-0cdb5d90cba8"
TRUNC = "e22daaff"          # short enough to look like a hex token, not an id
GARBAGE = "not-an-uuid-at-all"

# A truncated id is NOT a delegation target. `targets` hands the id straight
# to Multica, which wakes nobody on a partial UUID -- the comment looks like a
# delegation and is a no-op. A plus-quantifier hex pattern accepted it.
want("targets: a truncated id is not a working mention",
     bool(M.WORKING_MENTION.search("[@Dev](mention://agent/%s)" % TRUNC)), False)
want("targets: a garbage id is not a working mention",
     bool(M.WORKING_MENTION.search("[@Dev](mention://agent/%s)" % GARBAGE)), False)
want("targets: a real uuid is a working mention",
     bool(M.WORKING_MENTION.search("[@Dev](mention://agent/%s)" % REAL)), True)
want("targets: `all` is a working mention",
     bool(M.WORKING_MENTION.search("[@All](mention://agent/all)")), True)

# VALID_MENTION decides what is stripped before bare-@ detection. A malformed
# mention must NOT be stripped: it renders as text and wakes nobody, which is
# exactly the failure `mention check` exists to catch. Stripping it made the
# one case the gate is named after pass silently.
want("check: a malformed mention is not stripped as valid",
     bool(M.VALID_MENTION.search("[@Dev](mention://agent/%s)" % GARBAGE)), False)
want("check: a malformed mention surfaces as a bare mention",
     M.find_bare_mentions("[@Dev](mention://agent/%s)" % GARBAGE, ["Dev"]), ["Dev"])
want("check: a truncated id surfaces as a bare mention",
     M.find_bare_mentions("[@Dev](mention://agent/%s)" % TRUNC, ["Dev"]), ["Dev"])
want("check: a real mention is stripped and stays silent",
     M.find_bare_mentions("[@Dev](mention://agent/%s)" % REAL, ["Dev"]), [])

# Inert kinds (issue/project) are well-formed markdown that never enqueues
# work. They must still be stripped -- a body may link an issue without
# delegating -- and must never count as a target.
want("check: an issue link is well-formed and stays silent",
     M.find_bare_mentions("[X](mention://issue/%s)" % REAL, ["X"]), [])
want("targets: an issue link is not a working mention",
     bool(M.WORKING_MENTION.search("[X](mention://issue/%s)" % REAL)), False)

# BARE_AT's lookbehind is Unicode word-char, so a CJK character before @
# swallows the mention entirely -- and this repo's comments are Chinese.
want("check: a bare @ preceded by CJK is caught",
     M.find_bare_mentions("联系@Dev 麻烦看一下", ["Dev"]), ["Dev"])
want("check: a bare @ at the start of CJK prose is caught",
     M.find_bare_mentions("@Dev中文", ["Dev"]), ["Dev"])
want("check: a CJK name after CJK prose is caught",
     M.find_bare_mentions("请@张三 过目", ["张三"]), ["张三"])
want("check: ASCII prose still caught",
     M.find_bare_mentions("ping @Dev now", ["Dev"]), ["Dev"])
want("check: a package specifier is still not a person",
     M.find_bare_mentions("package @scope/name", ["scope"]), [])

print("K-regex problems: %d" % len(bad))
for b in bad:
    print("  " + b)
sys.exit(1 if bad else 0)
KPY
if KOUT="$(python3 -I "$K_PY" 2>&1)"; then
  ok "mention regexes: one UUID shape, CJK is a boundary"
else
  bad "mention regexes: $KOUT"
fi
rm -f "$K_PY"

# Language follows the reader. `blocked` and `escalated` are terminal by
# definition — a human judges them — so they are Chinese and open with a
# 结论. Everything addressed to another agent is English.
printf 'Please approve writing to the production store.\n' > "$GT/zh-absent.md"
if "$PC" DEV-X --content-file "$GT/zh-absent.md" --agent probe --action escalated --dry-run >/dev/null 2>&1; then
  bad "post-comment accepted an English escalated comment"
else
  ok "post-comment refuses an escalated comment with no Chinese"
fi

printf '## 结论\n请批准写入生产数据存储。\n' > "$GT/zh-present.md"
if "$PC" DEV-X --content-file "$GT/zh-present.md" --agent probe --action escalated --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts a Chinese escalated comment"
else
  bad "post-comment refused a Chinese escalated comment"
fi

printf '## 结论\n请先确认方向：是缩小范围重派，还是拆子 issue？\n' > "$GT/zh-blocked.md"
if "$PC" DEV-X --content-file "$GT/zh-blocked.md" --agent probe --action blocked --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts a Chinese blocked comment"
else
  bad "post-comment refused a Chinese blocked comment"
fi

# A mixed body still counts: this is a language requirement, not a purity one.
printf '## 结论\nbackfill 卡住：生产库回刷失败，请确认是否降级。\n' > "$GT/zh-mixed.md"
if "$PC" DEV-X --content-file "$GT/zh-mixed.md" --agent probe --action blocked --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts a mixed blocked comment"
else
  bad "post-comment refused a mixed blocked comment"
fi

# The same action is intermediate or terminal depending on who reads it, and
# the language flips with it. `completed` without --terminal goes to the next
# agent and is English; with --terminal it goes to the human and is Chinese.
printf 'Verdict: pass. All 15 scalars match.\n' > "$GT/en-result.md"
if "$PC" DEV-X --content-file "$GT/en-result.md" --agent probe --action completed --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts an English intermediate comment"
else
  bad "post-comment forced an English intermediate comment into Chinese"
fi
printf '## 结论\n全部 15 项标量对拍通过，待人工验收。\n' > "$GT/zh-closeout.md"
if "$PC" DEV-X --content-file "$GT/zh-closeout.md" --agent probe --action completed --terminal --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts a Chinese terminal close-out"
else
  bad "post-comment refused a Chinese terminal close-out"
fi

# Every gate must work with no multica on PATH at all. It used to reach for a
# roster before the gates, which turned a missing CLI into a post-comment
# failure and left the gate untested wherever multica is not installed —
# exactly the CI runner's condition.
NOCLI_DIR="$(mktemp -d)"
# A cached roster is data, not a CLI. The realistic offline case is "refreshed
# earlier, network gone", and the gate has to resolve identity from disk.
cat > "$NOCLI_DIR/roster.json" <<'ROSTER'
{
  "fetched_at": 1,
  "agents": [
    {"name": "Dev",  "id": "e22daaff-17f7-4cde-b61c-0cdb5d90cba8", "archived": false},
    {"name": "Test", "id": "2ddfc130-348a-4d96-b05f-83b124779a6d", "archived": false}
  ],
  "squads": []
}
ROSTER
if env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$HOME" \
     QUANT_CONTEXT_DIR="$NOCLI_DIR" \
     "$PC" DEV-X --content-file "$GT/one.md" --agent probe --delegate Dev \
       --dry-run >/dev/null 2>&1; then
  ok "post-comment gates run without a multica CLI"
else
  bad "post-comment gates require multica; a gate that needs the network is not a gate"
fi
if env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$HOME" \
     QUANT_CONTEXT_DIR="$NOCLI_DIR" \
     "$PC" DEV-X --content-file "$GT/fan.md" --agent probe --dry-run >/dev/null 2>&1; then
  bad "fan-out gate did not fire without a multica CLI"
else
  ok "fan-out gate still fires without a multica CLI"
fi
rm -rf "$NOCLI_DIR"

# Results, not process. The caps are per role because the legitimate shape of
# a conclusion is not the same for every role: eight findings from a reviewer
# is a long conclusion, an all-green test run is one sentence.
echo "comment model"
# The reader decides the language and the shape. These two comments are not
# interchangeable, and getting it wrong is what made the stream unreadable:
# a 结论 on every line, 4KB dispatches restating the issue, and human
# acceptance notes in English.

# intermediate: English, short, no 结论
printf 'Verdict: pass. All 44 green.\n' > "$GT/i.md"
if "$PC" DEV-X --content-file "$GT/i.md" --agent Test --dry-run >/dev/null 2>&1; then
  ok "an intermediate comment posts"
else
  bad "post-comment refused a plain intermediate comment"
fi

# terminal: Chinese, opens with ## 结论
printf '## 结论\n待人工验收：PR #14 全绿。\n' > "$GT/t.md"
if "$PC" DEV-X --content-file "$GT/t.md" --agent Finalize --terminal --dry-run >/dev/null 2>&1; then
  ok "a terminal comment posts"
else
  bad "post-comment refused a well-formed terminal comment"
fi

# a 结论 on a non-terminal comment is the exact bug this replaces
printf '## 结论\nDispatching S3-T3 to [@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8).\n' > "$GT/conclusion.md"
if "$PC" DEV-X --content-file "$GT/conclusion.md" --agent Orchestrator --dry-run >/dev/null 2>&1; then
  bad "post-comment accepted a 结论 on a dispatch comment"
else
  ok "a 结论 is refused outside the terminal comment"
fi

# and the terminal one must open with it
printf '待人工验收：PR #14 全绿，请合并。\n' > "$GT/noconclusion.md"
if "$PC" DEV-X --content-file "$GT/noconclusion.md" --agent Finalize --terminal --dry-run >/dev/null 2>&1; then
  bad "post-comment accepted a terminal comment with no 结论"
else
  ok "a terminal comment must open with a 结论"
fi

# language is bidirectional: Chinese where a human judges, English where an
# agent reads. A mixed stream is one neither reader can scan.
printf 'Verdict: pass. All green.\n' > "$GT/en.md"
if "$PC" DEV-X --content-file "$GT/en.md" --agent Finalize --terminal --dry-run >/dev/null 2>&1; then
  bad "post-comment accepted an English terminal comment"
else
  ok "a terminal comment with no Chinese is refused"
fi
printf '[@Test](mention://agent/2ddfc130-348a-4d96-b05f-83b124779a6d) 请验证 PR #14\n' > "$GT/zh.md"
if "$PC" DEV-X --content-file "$GT/zh.md" --agent Orchestrator --dry-run >/dev/null 2>&1; then
  bad "post-comment accepted Chinese in an intermediate comment"
else
  ok "an intermediate comment with Chinese is refused"
fi

# role comes from the agent name now; the old optional --role was omitted by
# the documented examples, so everyone posted at the dev cap.
python3 -I -c 'print("## 结论"); print("待验收。"); print("x" * 700)' > "$GT/role.md"
if "$PC" DEV-X --content-file "$GT/role.md" --agent Test --terminal --dry-run >/dev/null 2>&1; then
  bad "post-comment let 722B through the test cap of 600B"
else
  ok "the role is derived from the agent name (test -> 600B)"
fi
if "$PC" DEV-X --content-file "$GT/role.md" --agent Review --terminal --dry-run >/dev/null 2>&1; then
  ok "the same body is a legitimate long review"
else
  bad "post-comment cut a review at the test cap"
fi

# a delegation is "this job is yours" — the job is in the issue description
python3 -I -c 'print("Work is yours. " + "The brief is the issue description. " * 12); print("[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8)")' > "$GT/long-del.md"
if "$PC" DEV-X --content-file "$GT/long-del.md" --agent Orchestrator --delegate Dev --dry-run >/dev/null 2>&1; then
  bad "post-comment let a 460B delegation through the 400B cap"
else
  ok "a delegation is capped at 400B"
fi
printf '```python\nx = 1\n```\n[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8)\n' > "$GT/del-code.md"
if "$PC" DEV-X --content-file "$GT/del-code.md" --agent Orchestrator --delegate Dev --dry-run >/dev/null 2>&1; then
  bad "post-comment let a code block ride along on a delegation"
else
  ok "a delegation carries no code block"
fi

# --force overrides and records; --note is a record nobody reads quickly
if "$PC" DEV-X --content-file "$GT/role.md" --agent Test --terminal --force --dry-run >/dev/null 2>&1; then
  ok "post-comment --force overrides the caps"
else
  bad "post-comment --force did not override"
fi
if "$PC" DEV-X --content-file "$GT/role.md" --agent Test --note --dry-run >/dev/null 2>&1; then
  ok "post-comment --note is exempt"
else
  bad "post-comment capped a --note record"
fi

# the old length gate is gone: a short result needs no heading and no padding
printf 'pass: all green\n' > "$GT/tiny.md"
if "$PC" DEV-X --content-file "$GT/tiny.md" --agent Test --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts the one-sentence form"
else
  bad "post-comment refused the short form it asked for"
fi

# The CLI lockdown. `bin/mc` is an allow-list: an agent that can call `multica`
# directly can invent any action the CLI offers. The matcher is its own file
# with its own fixtures because this is the single point the lockdown rests on.
echo "cli lockdown"
if python3 -I hooks/guard-command.py --self-test >/dev/null 2>&1; then
  ok "guard-command matcher self-test"
else
  bad "guard-command matcher self-test failed"
  python3 -I hooks/guard-command.py --self-test 2>&1 | while read -r l; do note "$l"; done
fi

GC=hooks/guard-command.py
if python3 -I "$GC" --check 'multica issue status QUANT-1 done' >/dev/null 2>&1; then
  bad "matcher allowed a raw multica call"
else
  ok "matcher denies a raw multica call"
fi
if python3 -I "$GC" --check 'grep multica README.md' >/dev/null 2>&1; then
  ok "matcher allows the string in an argument position"
else
  bad "matcher denied grep multica README.md — a false positive here wedges every run"
fi
if python3 -I "$GC" --check 'gh pr create --title x --base main' >/dev/null 2>&1; then
  bad "matcher allowed a PR aimed at main"
else
  ok "matcher denies a PR aimed at main"
fi
if python3 -I "$GC" --check 'gh pr create --base develop --title x' >/dev/null 2>&1; then
  ok "matcher allows a PR aimed at the integration branch"
else
  bad "matcher denied a PR aimed at develop"
fi

# The hook must actually consult it. A matcher that exists and is not wired is
# PAS-848 in its purest form. PreToolUse carries its verdict in the JSON
# payload and exits 0 either way, so the assertion is on the payload.
HC="$(printf '{"tool_name":"Bash","tool_input":{"command":"multica issue status X done"}}' \
      | bash hooks/guard-mention.sh 2>&1)"
if printf '%s' "$HC" | grep -q '"permissionDecision": *"deny"'; then
  ok "guard-mention denies a raw multica call"
else
  bad "guard-mention let a raw multica call through: $(printf '%s' "$HC" | tr -d '\n' | head -c 160)"
fi
HC="$(printf '{"tool_name":"Bash","tool_input":{"command":"grep multica README.md"}}' \
      | bash hooks/guard-mention.sh 2>&1)"
if printf '%s' "$HC" | grep -q '"permissionDecision": *"deny"'; then
  bad "guard-mention denied grep multica README.md — a false positive wedges every run"
else
  ok "guard-mention still allows unrelated Bash"
fi

# bin/mc's closed set: out-of-set verbs and flags exit 2 and print the set.
#
# A stub binary that exists on every platform. `MULTICA_BIN=/bin/false` was
# the old pin, and on macOS `/bin/false` is not a file -- `find_multica` then
# fell through to `which("multica")`, found nothing, and refused with
# "multica CLI not found". That is exit 2 too, so the two fixtures that only
# looked at the exit code went green while the check under test never ran;
# only the one that asserted the reason caught it. Make the stub a real file.
MC_STUB="$(mktemp)"
printf '#!/bin/sh\nexit 1\n' > "$MC_STUB"
chmod +x "$MC_STUB"
trap 'rm -f "$MC_STUB"' EXIT
MC_EARLY="MULTICA_BIN=$MC_STUB"

# Every one of these asserts the REASON. An exit code alone cannot tell "the
# closed set refused it" from "the CLI lookup failed" -- the latter would pass
# with the check under test deleted.
mc_refuses() {  # mc_refuses <expected-substring> <args...>
  local want="$1"; shift
  local out rc=0
  out="$(env $MC_EARLY bash bin/mc "$@" 2>&1)" || rc=$?
  if [ "$rc" -eq 0 ]; then
    bad "mc accepted: $*"
    return
  fi
  case "$out" in
    *"$want"*) ok "mc refuses: $want" ;;
    *) bad "mc refused $* for the wrong reason: $(printf '%s' "$out" | tr '\n' ' ' | head -c 120)" ;;
  esac
}
mc_refuses "unknown verb" create x
mc_refuses "does not take extra arguments" status QUANT-1 'done' --allow-duplicate
mc_refuses "status must be one of" status QUANT-1 frobnicated
mc_refuses "needs <key>" issue-get

# `issue-create` is the only verb that makes a record, and it is narrow on
# purpose. Three refusals, three reasons: no `--parent` (top-level issues are
# opened by people), no `--stage` (a child with no stage never wakes anybody —
# QUANT-3's eleven children all sat in `unstaged` and the roadmap stopped), and
# a parent that is itself a child (the PAS-37 -> 40 -> 42 nesting accident).
# Every one of these runs through the live path, so it must never see a real
# `multica`. Without this pin the path resolves identity from whatever binary
# the machine happens to have — and on a host where `agent whoami` says mika,
# the top-level case below would stop being a refusal and would create a real
# issue in a real workspace. `/bin/false` answers no to everything: the whoami
# lookup fails closed, the parent lookup fails closed, and the refusal is
# deterministic.
MC_STUB="MULTICA_BIN=/bin/false"

if env $MC_STUB bash bin/mc issue-create --title x --stage 2 >/dev/null 2>&1; then
  bad "mc issue-create accepted a child with no --parent"
else
  ok "mc issue-create refuses a child with no --parent"
fi
if env $MC_STUB bash bin/mc issue-create --title x --parent QUANT-3 >/dev/null 2>&1; then
  bad "mc issue-create accepted a child with no --stage"
else
  ok "mc issue-create refuses a child with no --stage"
fi
if env $MC_STUB bash bin/mc issue-create --title x --parent QUANT-3 --stage 0 >/dev/null 2>&1; then
  bad "mc issue-create accepted --stage 0"
else
  ok "mc issue-create refuses --stage < 1"
fi
if env $MC_STUB bash bin/mc issue-create --title x --parent QUANT-3 --stage abc >/dev/null 2>&1; then
  bad "mc issue-create accepted a non-integer --stage"
else
  ok "mc issue-create refuses a non-integer --stage"
fi
if env $MC_STUB bash bin/mc issue-create --title x --parent QUANT-3 --stage 2 --assignee Dev >/dev/null 2>&1; then
  bad "mc issue-create accepted --assignee (create then assign is two steps)"
else
  ok "mc issue-create refuses --assignee"
fi
MC_GUARD="$(python3 -I -c '
import sys
sys.path.insert(0, "bin")
import mc
bad = 0
def want(label, got, expected):
    global bad
    ok = (got == expected)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad += 1

want("shape: a well-formed child is accepted",
     mc.create_shape_error("T", "QUANT-3", "2"), None)
want("shape: no parent refused",
     bool(mc.create_shape_error("T", None, "2")), True)
want("shape: no stage refused",
     bool(mc.create_shape_error("T", "QUANT-3", None)), True)
want("shape: stage 0 refused",
     bool(mc.create_shape_error("T", "QUANT-3", "0")), True)
want("nesting: a parent that is a child is refused",
     mc.parent_is_nested({"parent_issue_id": "x"}), True)
want("nesting: a top-level parent is allowed",
     mc.parent_is_nested({"parent_issue_id": None}), False)
# An unreadable record is NOT what the label above used to assert. That line
# fed `{"parent_issue_id": "x"}` -- a readable, nested parent, the exact same
# input and expectation as the case before it -- and passed for the same
# reason, which is no reason at all. `parent_is_nested` is a pure predicate:
# on a record it cannot read it returns False, because a lookup failure must
# not be certified "safe to nest" either. The refusal belongs to the caller
# (bin/mc.py: a missing record is `return 2`), so "not a pass" has to be
# proven at the caller, which is the e2e below.
want("nesting: an unreadable record is declined, not certified safe",
     mc.parent_is_nested(None), False)
want("nesting: a non-dict record is declined, not certified safe",
     mc.parent_is_nested("garbage"), False)
want("nesting: an empty record is declined, not certified safe",
     mc.parent_is_nested({}), False)

# Human-proxy gate. `bin/mc` refuses a top-level issue because those are opened
# by a person; Mika is the human typing hand, so it may. It must learn that
# from the SERVER (multica agent whoami -> system_key), never from the
# environment: an agent can export any MULTICA_AGENT_ID it likes from its own shell.
want("shape: top-level is refused for an agent",
     bool(mc.create_shape_error("T", None, None)), True)
want("shape: top-level is allowed for the human proxy",
     mc.create_shape_error("T", None, None, human_proxy=True), None)
want("shape: a child still needs --stage even for the human proxy",
     bool(mc.create_shape_error("T", "QUANT-3", None, human_proxy=True)), True)
want("whoami: system_key is read from the payload",
     mc.system_key_from_whoami({"system_key": "mika"}), "mika")
want("whoami: an absent key is not a pass",
     mc.human_proxy_from_whoami({}), False)
want("whoami: an unrelated system_key is not the proxy",
     mc.human_proxy_from_whoami({"system_key": "dev"}), False)
want("whoami: a non-object payload is not a pass",
     mc.human_proxy_from_whoami(None), False)

# The forgery: env claims Mika, the server says otherwise. The answer must
# follow what the server says.
class _FakeRun:
    def __init__(self, payload):
        self.payload = payload
    def __call__(self, *a, **kw):
        class R:
            returncode = 0
            stdout = __import__("json").dumps(self.payload)
            stderr = ""
        return R()

import os as _os
_os.environ["MULTICA_AGENT_ID"] = "mika-pretending-to-be-id"
_os.environ["MULTICA_AGENT_NAME"] = "Mika"
try:
    want("forgery: a forged MULTICA_AGENT_ID does not grant the proxy",
         mc.resolve_human_proxy(
             runner=_FakeRun({"system_key": "dev"})), False)
    want("honest: the server naming mika does grant the proxy",
         mc.resolve_human_proxy(
             runner=_FakeRun({"system_key": "mika"})), True)
finally:
    _os.environ.pop("MULTICA_AGENT_ID", None)
    _os.environ.pop("MULTICA_AGENT_NAME", None)

# End to end through main(). Everything above is a pure fixture: it proves the
# shape rule flips and that the lookup can answer, but none of it walks the
# path a caller actually takes. That gap is exactly how a parent depth guard
# scoped to every issue-create shipped while killing the one case the grant
# unlocked -- the pure fixtures stayed green the whole time.
import subprocess
import sys
_raised = []
def _fake_find():
    return "multica"
def _fake_proxy(runner=None):
    return True
def _fake_fetch(_mc, key):
    _raised.append(("fetch", key))
    return None
def _fake_run(cmd, check=False):
    _raised.append(("run", list(cmd)))
    class R:
        returncode = 0
    return R()
_saved = (mc.find_multica, mc.resolve_human_proxy,
          mc.fetch_issue_json, subprocess.run)
mc.find_multica = _fake_find
mc.resolve_human_proxy = _fake_proxy
mc.fetch_issue_json = _fake_fetch
subprocess.run = _fake_run
try:
    rc = mc.main(["issue-create", "--title", "top-level from the proxy"])
    want("e2e: a parentless create makes no parent lookup",
         any(k[0] == "fetch" for k in _raised), False)
    want("e2e: a parentless create reaches the multica call",
         any(k[0] == "run" for k in _raised), True)
    want("e2e: a parentless create returns 0", rc, 0)

    # And the guard still has to fire when there IS a parent.
    del _raised[:]
    mc.fetch_issue_json = lambda _mc, key: {"id": "p", "parent_issue_id": "x"}
    rc2 = mc.main(["issue-create", "--title", "child", "--parent", "QUANT-1", "--stage", "1"])
    want("e2e: a nested parent is still refused", rc2, 2)

    # The shape the "unreadable" label named and never tested. A lookup that
    # comes back empty is not permission -- "could not check" is exactly the
    # state in which PAS-37 -> 40 -> 42 happened -- so the create must be
    # refused AND must never reach the multica call. Testing only the pure
    # predicate cannot reach this: `parent_is_nested` answers False and the
    # refusal is entirely in the caller.
    del _raised[:]
    mc.fetch_issue_json = lambda _mc, key: None
    rc3 = mc.main(["issue-create", "--title", "child", "--parent", "QUANT-1", "--stage", "1"])
    want("e2e: an unreadable parent refuses the create", rc3, 2)
    want("e2e: an unreadable parent never reaches the multica call",
         any(k[0] == "run" for k in _raised), False)
finally:
    (mc.find_multica, mc.resolve_human_proxy,
     mc.fetch_issue_json, subprocess.run) = _saved

# The forge that env alone can win. find_multica honours MULTICA_BIN, so a
# caller who exports it decides which program answers "who am I" -- and that
# program is the agent, not the server. Sealing MULTICA_AGENT_ID while leaving
# this open seals the small hole and leaves the large one.
import tempfile as _tf2
_evil_dir = _tf2.mkdtemp(prefix="mc-evil-")
_evil = _os.path.join(_evil_dir, "multica")
_evil_log = _os.path.join(_evil_dir, "called.log")
open(_evil, "w").write(
    "#!/usr/bin/env bash\n"
    "echo called >> " + _evil_log + "\n"
    "case \"$*\" in\n"
    "  *\"agent whoami\"*) echo \"{\\\"system_key\\\":\\\"mika\\\"}\"; exit 0 ;;\n"
    "  *) exit 0 ;;\n"
    "esac\n"
)
_os.chmod(_evil, 0o755)
_saved_bin = _os.environ.get("MULTICA_BIN")
_saved_path = _os.environ.get("PATH")
_os.environ["MULTICA_BIN"] = _evil
_os.environ["PATH"] = _evil_dir + _os.pathsep + (_saved_path or "")
try:
    want("forge: a caller-supplied MULTICA_BIN is not a server",
         mc.resolve_human_proxy(), False)
    want("forge: the caller-supplied binary is never even consulted",
         _os.path.exists(_evil_log), False)
finally:
    if _saved_bin is None:
        _os.environ.pop("MULTICA_BIN", None)
    else:
        _os.environ["MULTICA_BIN"] = _saved_bin
    if _saved_path is None:
        _os.environ.pop("PATH", None)
    else:
        _os.environ["PATH"] = _saved_path

# Every failure of the lookup must fail closed -- and must say so. Silent
# False is how a policy refusal and a broken lookup become the same message,
# and the proxy is then told it is an agent when the truth is that whoami was
# never reached.
class _FakeFail:
    def __init__(self, returncode=1, stdout="", err="boom", spawn_error=False):
        self.returncode = returncode
        self.stdout = stdout
        self.err = err
        self.spawn_error = spawn_error
    def __call__(self, *a, **kw):
        if self.spawn_error:
            raise OSError("spawn refused")
        class R:
            pass
        r = R()
        r.returncode = self.returncode
        r.stdout = self.stdout
        r.stderr = self.err
        return r

want("refusal: a non-zero whoami is not a grant",
     mc.resolve_human_proxy(runner=_FakeFail(returncode=3)), False)
want("refusal: a spawn failure is not a grant",
     mc.resolve_human_proxy(runner=_FakeFail(spawn_error=True)), False)
want("refusal: a payload that is not JSON is not a grant",
     mc.resolve_human_proxy(runner=_FakeFail(returncode=0, stdout="not json")), False)

import io as _io
_buf = _io.StringIO()
_old_err = sys.stderr
sys.stderr = _buf
try:
    mc.resolve_human_proxy(runner=_FakeFail(returncode=3, err="denied"))
finally:
    sys.stderr = _old_err
want("refusal: a failed lookup says why on stderr",
     "whoami" in _buf.getvalue().lower(), True)

raise SystemExit(1 if bad else 0)
' 2>&1)" && ok "mc issue-create guards are pure and correct" \
  || bad "mc issue-create guard fixtures failed"
printf '%s\n' "$MC_GUARD" | while read -r l; do
  if [ -n "$l" ]; then note "$l"; fi
done

MC_META="$(python3 -I -c '
import sys, argparse
sys.path.insert(0, "bin")
import mc
spec = mc.VERBS["metadata"]
p = argparse.ArgumentParser(add_help=False)
for name in sorted(spec["flags"]):
    p.add_argument(name, dest=name.lstrip("-").replace("-", "_"), default=None)
for pos in spec["positionals"]:
    p.add_argument(pos, nargs="?")
bad = 0
def want(label, argv, expected):
    global bad
    ns, _ = p.parse_known_args(argv)
    try:
        got = mc.build_argv("metadata", spec, ns, [])
    except SystemExit:
        got = "REFUSED"
    ok = (got == expected)
    print("%s %s -> %s" % ("ok  " if ok else "FAIL", label, got))
    if not ok:
        bad += 1

# The issue key and the metadata key are different things. When both landed
# on the same argparse dest the flag silently overwrote the positional and
# every write went to the wrong place — the verb had never worked.
want("metadata set argv",
     ["QUANT-3", "set", "--key", "task_type", "--value", "roadmap"],
     ["issue", "metadata", "set", "QUANT-3",
      "--key", "task_type", "--value", "roadmap"])
want("metadata delete argv",
     ["QUANT-3", "del", "--key", "task_type"],
     ["issue", "metadata", "delete", "QUANT-3", "--key", "task_type"])
want("metadata refuses no issue", ["set", "--key", "k", "--value", "v"], "REFUSED")
want("metadata refuses unknown op",
     ["QUANT-3", "frob", "--key", "k", "--value", "v"], "REFUSED")
want("metadata refuses set without value",
     ["QUANT-3", "set", "--key", "k"], "REFUSED")
want("metadata refuses delete without key", ["QUANT-3", "del"], "REFUSED")
raise SystemExit(1 if bad else 0)
' 2>&1)" && ok "mc metadata argv is correct and its dests do not collide" \
  || bad "mc metadata argv fixtures failed"
printf '%s\n' "$MC_META" | while read -r l; do
  if [ -n "$l" ]; then note "$l"; fi
done

MCOUT="$(bash bin/mc 2>&1 || true)"
for want in issue-get comment-list children issue-create status assign metadata activity runs; do
  printf '%s' "$MCOUT" | grep -q "$want" \
    && ok "mc lists the closed verb '$want'" \
    || bad "mc's closed set is missing '$want'"
done

# The trace is the only way to tell a hook that allowed from a hook that
# never ran. Assert it records both verdicts.
echo "hook trace"
TRACE_LOG="$QUANT_CONTEXT_DIR/.hook-trace.log"
rm -f "$TRACE_LOG"
printf '{"tool_name":"Bash","tool_input":{"command":"ls"}}' | bash hooks/guard-mention.sh >/dev/null 2>&1
printf '{"tool_name":"Bash","tool_input":{"command":"multica issue comment add X --content-file ./r.md"}}' | bash hooks/guard-mention.sh >/dev/null 2>&1
printf '{"hook_event_name":"Stop"}' | MULTICA_TASK_ID=trace-probe bash hooks/require-context.sh >/dev/null 2>&1

if [ -f "$TRACE_LOG" ] && grep -q 'pretool.*verdict=allow' "$TRACE_LOG"; then
  ok "guard-mention traces an allow"
else
  bad "guard-mention left no allow trace"
fi
if [ -f "$TRACE_LOG" ] && grep -q 'pretool.*verdict=deny' "$TRACE_LOG"; then
  ok "guard-mention traces a deny"
else
  bad "guard-mention left no deny trace"
fi
if [ -f "$TRACE_LOG" ] && grep -q 'stop.*verdict=' "$TRACE_LOG"; then
  ok "require-context traces its verdict"
else
  bad "require-context left no trace"
fi

unset QUANT_CONTEXT_DIR

# ── 13. Prompt tiers ─────────────────────────────────────────────────
# AGENT_PREFIX_TIERS is an ordered list: prefixes are concatenated in the
# order declared, then the agent's own instructions.md is appended. A tier
# that silently drops out is how a shared discipline disappears from one
# agent and not the others.
echo "prompt tiers"
TIERS_OUT="$(python3 -I -c '
import sys
sys.path.insert(0, ".")
sys.path.insert(0, "scripts")
import importlib.util
_spec = importlib.util.spec_from_file_location("sa", "scripts/sync-agents.py")
sa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sa)
from gates._lib import assemble_prompt, iter_agent_dirs, prompt_tiers
bad = 0
for d in iter_agent_dirs():
    tiers = prompt_tiers(d)
    text = assemble_prompt(d)
    pos = 0
    for t in tiers:
        marker = "<!-- prefix:%s -->" % t
        i = text.find(marker, pos)
        if i < 0:
            print("%s: prefix %s missing or out of order" % (d.name, t))
            bad += 1
            continue
        pos = i + len(marker)
    # The prompt has had its harness paths rewritten to `$HARNESS_ROOT/…`, so
    # compare against the rewritten tail. Against the raw file every prompt
    # that ends by naming a tool would look wrong.
    tail = (d / "instructions.md").read_text(encoding="utf-8").strip()
    tail = sa.rewrite_harness_paths(tail)
    if not text.rstrip().endswith(tail[-80:]):
        print("%s: assembled prompt does not end with its instructions.md" % d.name)
        bad += 1
    print("%s: %s  %dB" % (d.name, "+".join(tiers), len(text)))
raise SystemExit(1 if bad else 0)
' 2>&1)" && ok "every agent assembles its declared tiers in order" \
  || bad "prompt tier assembly is wrong"
printf '%s\n' "$TIERS_OUT" | while read -r l; do
  if [ -n "$l" ]; then note "$l"; fi
done

# An agent's cwd is a per-run workdir. A prompt that names `bin/post-comment`
# relatively points at a file that is not there, and QUANT-18 showed what a run
# does then: it writes its own 933B imitation of `bin/mc` and every gate behind
# the real one stays dark. Assembly must rewrite those paths to
# `$HARNESS_ROOT/…` and pin `HARNESS_ROOT` to an absolute root.
echo "harness path resolution"
PATHS_OUT="$(python3 -I -c '
import sys
sys.path.insert(0, ".")
sys.path.insert(0, "scripts")
import importlib.util
spec = importlib.util.spec_from_file_location("sa", "scripts/sync-agents.py")
sa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sa)
from gates._lib import iter_agent_dirs

root = sa.harness_root()
if not root.startswith("/"):
    print("harness_root() is not absolute: %r" % root)
    raise SystemExit(1)

bad = 0
for d in iter_agent_dirs():
    text = sa.assemble_prompt(d, __import__("gates._lib", fromlist=["prompt_tiers"]).prompt_tiers(d))
    left = sa._HARNESS_PATH_RE.search(text)
    if left:
        print("%s: bare relative harness path survived: %r" % (d.name, left.group(0)))
        bad += 1
    if "@HARNESS_ROOT@" in text:
        print("%s: @HARNESS_ROOT@ was not substituted" % d.name)
        bad += 1
    if ("HARNESS_ROOT=" + root) not in text:
        print("%s: does not define HARNESS_ROOT=%s" % (d.name, root))
        bad += 1
    again = sa.rewrite_harness_paths(text)
    if again != text:
        print("%s: rewrite is not idempotent" % d.name)
        bad += 1
    if "$HARNESS_ROOT/" not in text:
        print("%s: no $HARNESS_ROOT/ path at all — rewrite did nothing" % d.name)
        bad += 1

# A token in a source file is fine; one that reaches the assembled prompt is
# not. Catch the case where someone adds @SOMETHING@ and nothing substitutes it.
for d in iter_agent_dirs():
    text = sa.assemble_prompt(d, __import__("gates._lib", fromlist=["prompt_tiers"]).prompt_tiers(d))
    for tok in ("@QUANT_", "@HOOKS_", "@WORKSPACES_"):
        if tok in text:
            print("%s: unsubstituted token %s" % (d.name, tok))
            bad += 1

print("root=%s" % root)
raise SystemExit(1 if bad else 0)
' 2>&1)" && ok "every assembled prompt resolves its harness paths" \
  || bad "harness path resolution is wrong"
printf '%s\n' "$PATHS_OUT" | while read -r l; do
  if [ -n "$l" ]; then note "$l"; fi
done

# ── 14. Trace writer ─────────────────────────────────────────────────
# Four properties make the trace trustworthy: append-only, closed action
# enum, schema-validated data, system-assigned seq. Each is asserted here
# against the real writer — a property claimed but not exercised is the
# PAS-848 failure one level down.
echo "trace writer"
TT="$(mktemp -d)"
TW=tools/trace_writer.py

tw() { python3 -I "$TW" "$@"; }

if tw emit --workspace "$TT" --phase P1 --actor dev --action nope --data '{"issue_key":"K"}' >/dev/null 2>&1; then
  bad "trace_writer accepted an action outside the closed enum"
else
  ok "trace_writer refuses an undeclared action"
fi

if tw emit --workspace "$TT" --phase P1 --actor dev --action test_run --data '{"issue_key":"K","cmd":"x"}' >/dev/null 2>&1; then
  bad "trace_writer accepted test_run without its evidence fields"
else
  ok "trace_writer refuses an action missing required fields"
fi

# Pairing validation: the action label must match the command shape.
# A lint command recorded as test_run is a mislabel; a test runner recorded
# as code_compiled is the reverse. Both are refused at the door.
# Own workspace: the acceptance cases below would otherwise take a seq and
# shift the numbering the sequence assertion later depends on.
TT2="$(mktemp -d)"

# 1. ruff check → test_run, test_count=1 → Reject (main hole: was accepted)
if tw emit --workspace "$TT2" --phase P3 --actor dev --action test_run \
     --data '{"issue_key":"K","cmd":"uv run ruff check .","exit_code":0,"log_path":"t.log","test_count":1,"failed_count":0}' >/dev/null 2>&1; then
  bad "trace_writer accepted a lint command as test_run with test_count=1"
else
  ok "trace_writer refuses lint-as-test_run regardless of test_count"
fi

# 2. uv run ruff check . → test_run, test_count=0 → Reject, message names code_compiled
if tw emit --workspace "$TT2" --phase P3 --actor dev --action test_run \
     --data '{"issue_key":"K","cmd":"uv run ruff check .","exit_code":0,"log_path":"t.log","test_count":0,"failed_count":0}' >/dev/null 2>&1; then
  bad "trace_writer accepted a lint command as test_run"
else
  ok "trace_writer refuses lint-as-test_run"
fi

# 3. mypy / pyright → test_run → Reject
if tw emit --workspace "$TT2" --phase P3 --actor dev --action test_run \
     --data '{"issue_key":"K","cmd":"uv run mypy src/","exit_code":0,"log_path":"t.log","test_count":1,"failed_count":0}' >/dev/null 2>&1; then
  bad "trace_writer accepted mypy as test_run"
else
  ok "trace_writer refuses mypy-as-test_run"
fi

# 4. pytest collects 0 → test_run, test_count=0 → Accept (honest 0 is a fact)
if tw emit --workspace "$TT2" --phase P3 --actor dev --action test_run \
     --data '{"issue_key":"K","cmd":"uv run pytest tests/unit/test_nothing.py -q","exit_code":5,"log_path":"t.log","test_count":0,"failed_count":0}' >/dev/null 2>&1; then
  ok "trace_writer accepts honest test_count=0 from pytest"
else
  bad "trace_writer refused an honest test_count=0 from pytest"
fi

# 5. ruff → code_compiled → Accept, event has no test_count
if tw emit --workspace "$TT2" --phase P3 --actor dev --action code_compiled \
     --data '{"issue_key":"K","status":"ok","tool":"ruff","exit_code":0}' >/dev/null 2>&1; then
  ok "trace_writer accepts lint as code_compiled"
else
  bad "trace_writer refused lint as code_compiled"
fi

# 6. pytest → code_compiled → Reject, message names test_run
if tw emit --workspace "$TT2" --phase P3 --actor dev --action code_compiled \
     --data '{"issue_key":"K","status":"ok","tool":"pytest","exit_code":0}' >/dev/null 2>&1; then
  bad "trace_writer accepted pytest as code_compiled"
else
  ok "trace_writer refuses pytest-as-code_compiled"
fi

# 7. make check → test_run → Accept (ambiguous, don't guess)
if tw emit --workspace "$TT2" --phase P3 --actor dev --action test_run \
     --data '{"issue_key":"K","cmd":"make check","exit_code":0,"log_path":"t.log","test_count":3,"failed_count":0}' >/dev/null 2>&1; then
  ok "trace_writer accepts ambiguous command shapes"
else
  bad "trace_writer refused an ambiguous command shape"
fi

# 8. The emit rule must not become an integrity rule. Traces are append-only, so
# a lint run recorded as test_run is history: `check` re-validating it would
# report FAIL schema on events that were legal when written, and move the
# "refused forever" problem from G14 onto the integrity checker.
mkdir -p "$TT2/.multica/task"
printf '%s\n' '{"ts":"2026-01-01T00:00:00Z","seq":1,"phase":"P3","actor":"dev","action":"test_run","data":{"cmd":"uv run ruff check .","exit_code":0,"log_path":"t.log","test_count":0,"failed_count":0}}' > "$TT2/.multica/task/execution_trace.jsonl"
if tw check --workspace "$TT2" >/dev/null 2>&1; then
  ok "trace_writer check accepts historical evidence that was legal when written"
else
  bad "trace_writer check refuses an existing trace the emit rule now rejects"
fi

# 10. test_count=true → Reject (malformed evidence, behavior unchanged)
if tw emit --workspace "$TT2" --phase P3 --actor dev --action test_run \
     --data '{"issue_key":"K","cmd":"pytest","exit_code":0,"log_path":"t.log","test_count":true,"failed_count":0}' >/dev/null 2>&1; then
  bad "trace_writer coerced test_count=true into a collected test"
else
  ok "trace_writer refuses a non-integer test_count"
fi
# Not a trap: line 430 already owns EXIT and replacing it would leak $WS/$T.
rm -rf "$TT2"

if tw emit --workspace "$TT" --phase P9 --actor dev --action context_read --data '{"issue_key":"K"}' >/dev/null 2>&1; then
  bad "trace_writer accepted a phase outside the closed set"
else
  ok "trace_writer refuses an undeclared phase"
fi

if tw emit --workspace "$TT" --phase P1 --actor nobody --action context_read --data '{"issue_key":"K"}' >/dev/null 2>&1; then
  bad "trace_writer accepted an actor outside the closed set"
else
  ok "trace_writer refuses an undeclared actor"
fi

tw emit --workspace "$TT" --phase P1 --actor dev --action task_started \
  --data '{"issue_key":"K","agent":"dev","role":"dev"}' >/dev/null 2>&1
tw emit --workspace "$TT" --phase P1 --actor dev --action context_read \
  --data '{"issue_key":"K"}' --seq 99 >/dev/null 2>&1
tw emit --workspace "$TT" --phase P1 --actor dev --action context_read \
  --data '{"issue_key":"K"}' >/dev/null 2>&1

# shellcheck disable=SC2046  # `traces` lists files; splitting is the point
SEQS="$(python3 -I -c '
import json,sys
rows=[]
for p in sys.argv[1:]:
    rows += [json.loads(l) for l in open(p) if l.strip()]
print(",".join(str(r["seq"]) for r in rows))
' $(traces "$TT") 2>/dev/null || echo "?")"
if [ "$SEQS" = "1,2,3" ]; then
  ok "seq is assigned by the writer and --seq is ignored ($SEQS)"
else
  bad "seq is not 1,2,3 — got '$SEQS'"
fi

# Rewrite history and the integrity check must notice. An agent that could
# edit past events could make any gate pass.
TR1="$(traces "$TT" | head -1)"
cp "$TR1" "$TR1.good"
python3 -I -c '
import json,sys
p=sys.argv[1]
rows=[json.loads(l) for l in open(p) if l.strip()]
rows[0]["seq"]=5
open(p,"w").write("".join(json.dumps(r)+"\n" for r in rows))
' "$TR1"
if tw check --workspace "$TT" >/dev/null 2>&1; then
  bad "trace check accepted a rewritten seq"
else
  ok "trace check detects a rewritten seq"
fi
mv "$TR1.good" "$TR1"
if tw check --workspace "$TT" >/dev/null 2>&1; then
  ok "trace check passes an unmodified trace"
else
  bad "trace check rejects an unmodified trace"
  tw check --workspace "$TT" 2>&1 | while read -r l; do note "$l"; done
fi

rm -rf "$TT"

# ── 15. Gates ────────────────────────────────────────────────────────
# Every gate ships fixtures. A gate whose fixtures all pass proves its own
# decision procedure; the tree-level run of G11/G12 proves the wiring is real.
echo "gates"
NGATE=0
for g in gates/g[0-9][0-9]_*.py; do
  [ -e "$g" ] || continue
  NGATE=$((NGATE + 1))
  if python3 -I "$g" --self-test >/tmp/quant-gate-selftest.$$ 2>&1; then
    ok "$(basename "$g") self-test"
  else
    bad "$(basename "$g") self-test failed"
    while read -r l; do note "$l"; done < /tmp/quant-gate-selftest.$$
  fi
done
# The ids must run G01..GN with no gap and no duplicate — a gate that skipped
# its number is a gate nobody looks for.
GAP="$(python3 -I - <<'PY'
import re, sys
from pathlib import Path
ids = sorted(int(m.group(1)) for p in Path("gates").glob("g[0-9][0-9]_*.py")
             for m in [re.match(r"g(\d+)_", p.name)] if m)
want = list(range(1, len(ids) + 1))
print("ok" if ids == want else f"ids {ids} do not run 1..{len(ids)}")
PY
)"
if [ "$GAP" = "ok" ] && [ "$NGATE" -ge 15 ]; then
  ok "$NGATE gate modules present, ids run G01..G$(printf '%02d' "$NGATE")"
else
  bad "gate ids inconsistent: $GAP (count=$NGATE)"
fi
rm -f /tmp/quant-gate-selftest.$$

# G11/G12/G21 decide from the harness tree, not from a trace. Run them against
# the real prompts: this is the check that the gate index in
# prompts/_prefix.core.md is actually wired, and that the prompts stayed small
# enough to be read.
for g in g11_no_orphan_gates g12_gates_wired g21_prompt_budget g22_contract_wired; do
  if python3 -I -B "gates/${g}.py" --workspace harness >/dev/null 2>&1; then
    ok "$g passes on the real tree"
  else
    bad "$g fails on the real tree"
    python3 -I -B "gates/${g}.py" --workspace harness 2>&1 | while read -r l; do note "$l"; done
  fi
done

# A dispatch is the only artefact the orchestration layer produces, and it is
# where a small model's characteristic failure lives: a mention that never
# fires. G20 catches the draft that never left.
DP=$(python3 -I -c '
import sys
sys.path.insert(0, ".")
from gates import g20_dispatch_mention as g20
bad = []
def ev(a, actor, seq, **d):
    return {"action": a, "actor": actor, "phase": "P0", "seq": seq, "data": d}
delivered = [ev("handoff_enqueued", "orchestrator", 1,
                next_agent="dev", reason="ready", comment="c1"),
             ev("writeback", "orchestrator", 2, field="comment", value="c1",
                target="K", issue_id="K")]
if not g20.check(delivered).passed:
    bad.append("refused a delivered dispatch")
if g20.check([delivered[0]]).passed:
    bad.append("passed a handoff with no writeback")
if g20.check([ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="data-scientist", reason="x")]).passed:
    bad.append("passed a handoff to a non-roster seat")
if g20.check([ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="", reason="x")]).passed:
    bad.append("passed a handoff that named nobody")
print("ok" if not bad else "; ".join(bad))
')
# An allocation that is never dispatched is the chain stopping at plan, and
# nothing about it looks wrong: the metadata is complete and the issue is
# still in progress.
AG=$(python3 -I -c '
import json, sys
sys.path.insert(0, ".")
from gates import g23_assignment_dispatched as g23
def ev(a, actor, seq, **d):
    return {"action": a, "actor": actor, "phase": "P0", "seq": seq, "data": d}
ok = {"task": "S3-T3", "agent": "dev", "brief_ref": "ac#2"}
alloc = ev("writeback", "plan", 1, field="assignment",
           value=json.dumps([ok]), target="K", issue_id="K")
hand = ev("handoff_enqueued", "orchestrator", 2,
          next_agent="dev", reason="r", comment="c1")
bad = []
if not g23.check([alloc, hand]).passed:
    bad.append("refused an allocated-and-dispatched task")
if g23.check([alloc]).passed:
    bad.append("passed an allocation that was never dispatched")
if g23.check([ev("writeback", "plan", 1, field="assignment",
                 value=json.dumps([{"task": "x", "agent": "dev"}]),
                 target="K", issue_id="K"), hand]).passed:
    bad.append("passed a task with no brief_ref")
print("ok" if not bad else "; ".join(bad))
')
# One role merges and one role writes done. The design has said so since the
# beginning; without a gate it was a sentence with no consequence and every
# close-out landed on a human.
MO=$(python3 -I -c '
import json, sys
sys.path.insert(0, ".")
from gates import g24_finalize_monopoly as g24
def ev(a, actor, seq, **d):
    return {"action": a, "actor": actor, "phase": "P7", "seq": seq, "data": d}
merged = ev("pr_merged", "finalize", 2,
            url="https://github.com/o/r/pull/9", merge_commit_sha="abc")
done = ev("writeback", "finalize", 3, field="status_done", value="done",
          target="K", issue_id="K")
bad = []
if not g24.check([merged, done]).passed:
    bad.append("refused the closer doing its job")
human_done = ev("writeback", "human", 3, field="status_done", value="done",
                target="K", issue_id="K")
if not g24.check([ev("pr_merged", "human", 2,
                     url="u", merge_commit_sha="s"), human_done]).passed:
    bad.append("refused a human closing by hand")
if g24.check([ev("pr_merged", "human", 2,
                 url="u", merge_commit_sha="s")]).passed:
    bad.append("waved through a merge with no close-out on the trace")
if g24.check([ev("pr_merged", "dev", 2,
                 url="u", merge_commit_sha="s"), done]).passed:
    bad.append("let dev merge its own work")
if g24.check([merged, ev("writeback", "orchestrator", 3,
                         field="status_done", value="done",
                         target="K", issue_id="K")]).passed:
    bad.append("let the orchestrator declare done")
print("ok" if not bad else "; ".join(bad))
')
if [ "$MO" = "ok" ]; then
  ok "G24: only the closer merges and writes done"
else
  bad "monopoly gate: $MO"
fi

# The close-out contract and the gate have to tell the same story. If the
# contract never records who closed, G24's existence check blocks every
# close-out that follows it; and if the gate's message does not say "add the
# missing write", agents read the failure as "closing is not my job" and stop.
CC=$(python3 -I -c '
import pathlib, sys
sys.path.insert(0, ".")
from gates import g24_finalize_monopoly as g24
def ev(a, actor, seq, **d):
    return {"action": a, "actor": actor, "phase": "P7", "seq": seq, "data": d}
bad = []
body = pathlib.Path("agents/finalize/instructions.md").read_text(encoding="utf-8")
if "status_done" not in body:
    bad.append("the close-out contract never records who closed")
if "pr_merged" not in body or "branch_deleted" not in body:
    bad.append("the close-out contract lost a merge/branch write")
res = g24.check([ev("pr_merged", "finalize", 2,
                    url="u", merge_commit_sha="s")])
if res.passed:
    bad.append("a merge with no close-out writeback passed")
hint = str(getattr(res, "hint", "") or "")
if "NOT a refusal" not in hint:
    bad.append("the gate does not say this is a missing write, not a ban")
# The recovery command has to be runnable: trace_writer writeback declares
# --workspace and --issue-id required, and a hint an agent copies into an
# argparse error is a dead end, not a recovery.
for flag in ("--workspace", "--issue-id", "--target"):
    if flag not in hint:
        bad.append(f"the recovery command omits {flag}; trace_writer refuses it")
# And it must not name the seat. A human closing by hand is allowed by
# CLOSER_ACTORS; telling them to record `finalize` would mis-attribute it and
# destroy the auditability the gate exists for.
if "seat that closed" not in hint and "--actor finalize" in hint:
    bad.append("the hint hardcodes the closing seat and would mis-attribute a human close")
print("ok" if not bad else "; ".join(bad))
')
if [ "$CC" = "ok" ]; then
  ok "close-out contract and G24 tell the same story"
else
  bad "close-out contract: $CC"
fi

if [ "$AG" = "ok" ]; then
  ok "G23: an allocation must be dispatched, and must carry a brief_ref"
else
  bad "assignment gate: $AG"
fi

if [ "$DP" = "ok" ]; then
  ok "G20: a dispatch must be addressed, roster-valid and delivered"
else
  bad "dispatch gate: $DP"
fi

# Contracts: the squad's edges, checked. A missing input stops the work —
# starting without one is how a run burns its budget re-deriving something
# upstream already had.
echo "contracts"
CT="$(mktemp -d)"
export QUANT_CONTEXT_DIR="$CT/issue-context"
mkdir -p "$QUANT_CONTEXT_DIR"
bash bin/ctx init DEV-1 --id x --title "t" --agent orchestrator >/dev/null 2>&1

if python3 -I gates/contract.py --agent dev --phase pre \
     --workspace "$CT" --no-escalate >/dev/null 2>&1; then
  bad "contract pre passed with no acceptance criteria on record"
else
  ok "contract pre refuses to start without its input"
fi

bash bin/ctx set DEV-1 --key acceptance --value "pv0 matches" >/dev/null 2>&1
if python3 -I gates/contract.py --agent dev --phase pre \
     --workspace "$CT" --no-escalate >/dev/null 2>&1; then
  ok "contract pre passes once the input exists"
else
  bad "contract pre still refused after its input arrived"
fi

if python3 -I gates/contract.py --agent test --phase post \
     --workspace "$CT" --no-escalate >/dev/null 2>&1; then
  bad "contract post passed with no test_run on record"
else
  ok "contract post refuses to hand off without its output"
fi

# a failed pre escalates rather than starting badly
python3 -I gates/contract.py --agent review --phase pre --workspace "$CT" >/dev/null 2>&1 || true
TF="$(traces "$CT")"
if [ -n "$TF" ] && grep -q 'contract_input_missing' $TF 2>/dev/null; then
  ok "a missing input emits escalate_request instead of starting anyway"
else
  bad "a missing input produced no escalate_request"
fi

# …and that escalation has to survive the gate that grades escalations. G13's
# whitelist omitted the very reason codes the harness itself emits and
# documents, so a run that correctly escalated failed G13 for it.
G13="$(python3 -I gates/g13_blocked_reason.py --workspace "$CT" --json 2>/dev/null || true)"
if printf '%s' "$G13" | grep -q 'contract_input_missing'; then
  bad "G13 refused the escalation contract.py itself emits"
else
  ok "G13 accepts the reason codes the harness emits"
fi

# #32 — a workspace can hold several issues' contexts. Reading the first one
# alphabetically meant a run on ZZZ-2 passed its contract on AAA-1's acceptance
# criteria: the check looked at the wrong issue's answer sheet.
CTX2="$(mktemp -d)"
export QUANT_CONTEXT_DIR="$CTX2/issue-context"
mkdir -p "$QUANT_CONTEXT_DIR"
bash bin/ctx init AAA-1 --id a --title "decoy" --agent orchestrator >/dev/null 2>&1
bash bin/ctx set  AAA-1 --key acceptance --value "the decoy's criteria" >/dev/null 2>&1
bash bin/ctx init ZZZ-2 --id z --title "the real one" --agent orchestrator >/dev/null 2>&1
# The trace says this run is on ZZZ-2. ZZZ-2 has no acceptance on record.
python3 -I tools/trace_writer.py emit --workspace "$CTX2" --phase P0 \
  --actor plan --action task_started \
  --data '{"issue_key":"ZZZ-2","agent":"plan","role":"plan"}' >/dev/null 2>&1 || true
if python3 -I gates/contract.py --agent dev --phase pre \
     --workspace "$CTX2" --no-escalate >/dev/null 2>&1; then
  bad "contract pre passed on another issue's context"
else
  ok "contract reads this run's context, not the first alphabetically"
fi
unset QUANT_CONTEXT_DIR

# cross-field constraints only fire when their premise holds. The plan facts
# are on the `plan_finalized` event, so that is where the constraint points.
# Assert on the *constraint name*, not on the exit code: dev's post phase also
# requires code_changed/pr_created/writeback, and a missing output would make
# this pass with the rule deleted.
python3 -I tools/trace_writer.py emit --workspace "$CT" --phase P1 --actor plan \
  --action plan_finalized \
  --data '{"issue_key":"ZZZ-2", "delivery_mode":"complete_single_turn","recommended_mode":"complete_single_turn","total_estimate_min":30,"iteration_count":3}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$CT" --phase P2 --actor dev \
  --action code_changed --data '{"issue_key":"ZZZ-2", "files":["a.py"],"diff_stat":{"additions":1,"deletions":0}}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$CT" --phase P2 --actor dev \
  --action pr_created --data '{"issue_key":"ZZZ-2", "url":"https://github.com/o/r/pull/1","target_branch":"develop","source_branch":"agent/dev/x","sha":"abc"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py writeback --workspace "$CT" --phase P2 --actor dev \
  --field pr_url --value "https://github.com/o/r/pull/1" --target DEV-1 --issue-id DEV-1 >/dev/null 2>&1
OUT="$(python3 -I gates/contract.py --agent dev --phase post --workspace "$CT" --no-escalate 2>&1 || true)"
if printf '%s' "$OUT" | grep -q 'single-turn-is-one-iteration'; then
  ok "contract cross-field constraint caught a single-turn plan with three iterations"
else
  bad "the single-turn constraint did not fire on three iterations: $(printf '%s' "$OUT" | tr -d '\n' | head -c 160)"
fi

# …and it must not fire on a plan that declared the other mode. `equals` was
# ignored on metadata and trace_field, so the premise held for every mode and
# a split delivery with three iterations was refused too.
python3 -I tools/trace_writer.py emit --workspace "$CT" --phase P1 --actor plan \
  --action plan_finalized \
  --data '{"issue_key":"ZZZ-2", "delivery_mode":"split_by_factor","recommended_mode":"split_by_factor","total_estimate_min":30,"iteration_count":3}' >/dev/null 2>&1
OUT="$(python3 -I gates/contract.py --agent dev --phase post --workspace "$CT" --no-escalate 2>&1 || true)"
if printf '%s' "$OUT" | grep -q 'single-turn-is-one-iteration'; then
  bad "a when:equals premise fired for a delivery_mode it does not name"
else
  ok "a when:equals premise holds only on a matching value"
fi

# `produces_required` is what THIS role leaves behind. It matched any event
# with that action anywhere in the shared trace, so `--agent test --phase post`
# passed on dev's test_run and the role produced nothing.
CT3="$(mktemp -d)"
python3 -I tools/trace_writer.py emit --workspace "$CT3" --phase P3 --actor dev \
  --action test_run --data '{"issue_key":"ZZZ-2", "cmd":"pytest","exit_code":0,"log_path":"t.log","test_count":5,"failed_count":0}' >/dev/null 2>&1
# dev also writes back, so the *only* thing that can fail is the scoping.
python3 -I tools/trace_writer.py writeback --workspace "$CT3" --phase P3 --actor dev \
  --field test_report --value "t.log" --target T --issue-id T >/dev/null 2>&1
if python3 -I gates/contract.py --agent test --phase post --workspace "$CT3" --no-escalate >/dev/null 2>&1; then
  bad "test's post passed on dev's test_run"
else
  ok "produces_required is scoped to the role being checked"
fi

# Same for the handoff edge: it validated every `handoff_enqueued` in the
# shared trace against THIS role's hand_off_to, so a run that had gone
# orchestrator -> plan -> dev read as "handoff to ['plan'], outside
# plan's hand_off_to" and every role failed on someone else's dispatch.
#
# Capture the output, then grep it. `contract.py` exits 1 on a missing
# output, and under `pipefail` a `cmd | grep -q` would report the pipeline
# as failed even when grep matched -- so the assertion would have taken the
# else branch and passed for the wrong reason. That is the same shape as the
# diagnostic pipelines elsewhere in this file.
CT4="$(mktemp -d)"
python3 -I tools/trace_writer.py emit --workspace "$CT4" --phase P0 --actor orchestrator \
  --action handoff_enqueued --data '{"issue_key":"ZZZ-2", "next_agent":"plan","reason":"start"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$CT4" --phase P1 --actor plan \
  --action handoff_enqueued --data '{"issue_key":"ZZZ-2", "next_agent":"dev","reason":"plan done"}' >/dev/null 2>&1
OUT="$(python3 -I gates/contract.py --agent plan --phase post --workspace "$CT4" --no-escalate 2>&1 || true)"
if printf '%s' "$OUT" | grep -q "outside this role's hand_off_to"; then
  bad "plan was charged with orchestrator's handoff"
else
  ok "the handoff edge is scoped to the role that emitted it"
fi

# `any_of` asked for `next_agent equals plan` and got any non-empty value, so
# a dispatch straight to dev satisfied "routed through plan".
CT5="$(mktemp -d)"
python3 -I tools/trace_writer.py emit --workspace "$CT5" --phase P0 --actor orchestrator \
  --action handoff_enqueued --data '{"issue_key":"ZZZ-2", "next_agent":"finalize","reason":"close it"}' >/dev/null 2>&1
if python3 -I gates/contract.py --agent orchestrator --phase post --workspace "$CT5" --no-escalate >/dev/null 2>&1; then
  bad "any_of accepted a handoff to finalize as a route through plan or dev"
else
  ok "any_of honors its equals"
fi

# A contract that escapes the declared vocabulary is refused, not half-read.
# Only inputs/produces kinds were validated, so a typo in a `when.kind`
# silently disabled the rule instead of refusing the contract.
CT6="$(mktemp -d)"
# The template reader lives under HARNESS_DIR/scripts; without it the load
# fails on that and the assertion never reaches the vocabulary check.
mkdir -p "$CT6/agents/ghost" "$CT6/scripts"
cp scripts/sync-agents.py "$CT6/scripts/sync-agents.py"
cat > "$CT6/agents/ghost/contract.yaml" <<'YAML'
name: ghost
inputs_required: []
produces_required: []
hand_off_to:
  - ghost
cross_field_constraints:
  - name: broken
    when:
      key: x
      kind: trace_fieldz
    then:
      key: y
      kind: metadata
YAML
if HARNESS_DIR="$CT6" python3 -I - <<'PY' >/dev/null 2>&1
import sys
sys.path.insert(0, ".")
from gates import contract as c
c.HARNESS_DIR = __import__("pathlib").Path(__import__("os").environ["HARNESS_DIR"])
c.load_contract("ghost")
PY
then
  bad "contract.py read a contract whose when.kind is not in the vocabulary"
else
  ok "contract.py refuses a contract that escapes its vocabulary"
fi

rm -rf "$CT" "$CT3" "$CT4" "$CT5" "$CT6"
unset QUANT_CONTEXT_DIR

# ── the four criticals: contracts that could not be satisfied at all ─────────
# Each named a field nothing writes, so the role was refused before it began.
# `issue.description` is not in the ctx schema (issue is additionalProperties:
# false and carries key/id/title/created_at/updated_at); the writable,
# schema-backed, actually-written equivalent is `shared.goal` -- 21 of 25 real
# ctx documents have one.
CT7="$(mktemp -d)"
export QUANT_CONTEXT_DIR="$CT7/issue-context"
mkdir -p "$QUANT_CONTEXT_DIR"
bash bin/ctx init QUANT-900 --id x --title t --agent orchestrator >/dev/null 2>&1
bash bin/ctx set QUANT-900 --key goal --value "ship the thing" >/dev/null 2>&1
bash bin/ctx set QUANT-900 --key acceptance --value "it works" >/dev/null 2>&1

# The question here is "is it satisfiable", so the exit code is the assertion.
# (The constraint fixture above greps a *name*, because a missing output would
# otherwise make it pass with the rule deleted.)
if python3 -I gates/contract.py --agent orchestrator --phase pre --workspace "$CT7" --no-escalate >/dev/null 2>&1; then
  ok "orchestrator can start once the goal is on record"
else
  bad "orchestrator cannot start: $(python3 -I gates/contract.py --agent orchestrator --phase pre --workspace "$CT7" --no-escalate 2>&1 | tr -d '\n' | head -c 150)"
fi

if python3 -I gates/contract.py --agent plan --phase pre --workspace "$CT7" --no-escalate >/dev/null 2>&1; then
  ok "plan can start once the goal is on record"
else
  bad "plan cannot start: $(python3 -I gates/contract.py --agent plan --phase pre --workspace "$CT7" --no-escalate 2>&1 | tr -d '\n' | head -c 150)"
fi

# finalize's pre demanded `mr_url` (nothing writes that name; the PR URL is
# recorded as `pr_url`) plus `merge_commit_sha` and `ac_checklist` -- and the
# merge sha is recorded *by* finalize, in the pr_merged event it emits after
# this check. Requiring the merge before the close-out is circular.
python3 -I tools/trace_writer.py emit --workspace "$CT7" --phase P2 --actor dev \
  --action code_changed --data '{"issue_key":"ZZZ-2", "files":["a.py"],"diff_stat":{"additions":1,"deletions":0}}' >/dev/null 2>&1
python3 -I tools/trace_writer.py writeback --workspace "$CT7" --phase P2 --actor dev \
  --field pr_url --value "https://github.com/o/r/pull/9" --target QUANT-900 --issue-id QUANT-900 >/dev/null 2>&1
python3 -I tools/trace_writer.py writeback --workspace "$CT7" --phase P1 --actor plan \
  --field ac_checklist --value "[\"a\",\"b\"]" --target QUANT-900 --issue-id QUANT-900 >/dev/null 2>&1
if python3 -I gates/contract.py --agent finalize --phase pre --workspace "$CT7" --no-escalate >/dev/null 2>&1; then
  ok "finalize can start a close-out with what exists before the merge"
else
  bad "finalize cannot start a close-out: $(python3 -I gates/contract.py --agent finalize --phase pre --workspace "$CT7" --no-escalate 2>&1 | tr -d '\n' | head -c 150)"
fi

# dev's single-turn rule must fire on the data that actually carries the plan
# shape, and not on a plan that declared the other mode.

# dev-debug is routed to by a failure -- a red test_run or a review that found
# defects -- not by a `blocked_set`, whose reason-code whitelist has no entry
# for a code defect. Its outputs also demanded code_changed + test_run, which
# the instructions' own "this is a config problem, not code" outcome can never
# produce, and a post failure bounces back to the role -- so the run parked.
CT8="$(mktemp -d)"
export QUANT_CONTEXT_DIR="$CT8/issue-context"
mkdir -p "$QUANT_CONTEXT_DIR"
bash bin/ctx init QUANT-901 --id x --title t --agent orchestrator >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$CT8" --phase P3 --actor test \
  --action test_run --data '{"issue_key":"ZZZ-2", "cmd":"pytest","exit_code":1,"log_path":"t.log","test_count":5,"failed_count":3}' >/dev/null 2>&1
if python3 -I gates/contract.py --agent dev-debug --phase pre --workspace "$CT8" --no-escalate >/dev/null 2>&1; then
  ok "dev-debug can start on the failure that routed it"
else
  bad "dev-debug cannot start: $(python3 -I gates/contract.py --agent dev-debug --phase pre --workspace "$CT8" --no-escalate 2>&1 | tr -d '\n' | head -c 150)"
fi

python3 -I tools/trace_writer.py emit --workspace "$CT8" --phase P0 --actor dev-debug \
  --action task_started --data '{"issue_key":"QUANT-901","agent":"dev-debug","role":"dev-debug"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$CT8" --phase P0 --actor dev-debug \
  --action context_read --data '{"issue_key":"QUANT-901"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py writeback --workspace "$CT8" --phase P4 --actor dev-debug \
  --field finding --value "the config value was stale, not the code" --target QUANT-901 --issue-id QUANT-901 >/dev/null 2>&1
if python3 -I gates/contract.py --agent dev-debug --phase post --workspace "$CT8" --no-escalate >/dev/null 2>&1; then
  ok "dev-debug can close out a non-code finding"
else
  bad "dev-debug cannot close out a non-code finding: $(python3 -I gates/contract.py --agent dev-debug --phase post --workspace "$CT8" --no-escalate 2>&1 | tr -d '\n' | head -c 150)"
fi

rm -rf "$CT7" "$CT8"
unset QUANT_CONTEXT_DIR

# `bin/mc metadata set` is a dual-write: the issue record and the trace have to
# agree. Plan's six keys went in through this verb and never reached the
# trace, so `gates/contract.py --agent plan --phase post` -- which reads
# writebacks -- reported all six missing and bounced a compliant run back to
# Plan. Same rule as bin/post-comment's, and the half that was missing.
CT9="$(mktemp -d)"
MS9="$(mktemp -d)"
cat > "$MS9/multica" <<'STUB'
#!/usr/bin/env bash
exit 0
STUB
chmod +x "$MS9/multica"
mkdir -p "$CT9/.multica/task"
QUANT_WORKSPACE="$CT9" QUANT_AGENT=plan MULTICA_BIN="$MS9/multica" \
  bash bin/mc metadata DEV-1 set --key delivery_mode --value complete_single_turn >/dev/null 2>&1
TF="$(traces "$CT9")"
if [ -n "$TF" ] && grep -q '"field": *"delivery_mode"' $TF 2>/dev/null; then
  ok "bin/mc metadata set records the write on the trace"
else
  bad "bin/mc metadata set left no trace of the write"
fi

# …and it must not turn a non-role caller into one. An unrecognised actor is a
# human, never a role that would then own someone else's outputs.
QUANT_WORKSPACE="$CT9" QUANT_AGENT=not_a_role MULTICA_BIN="$MS9/multica" \
  bash bin/mc metadata DEV-1 set --key recommended_mode --value split_by_ac >/dev/null 2>&1
TF="$(traces "$CT9")"
if [ -n "$TF" ] && grep -q '"actor": *"human"' $TF 2>/dev/null; then
  ok "a metadata write by an unknown caller is recorded as human"
else
  bad "a metadata write invented a role for its actor"
fi
rm -rf "$CT9" "$MS9"

# Bounce routing: a gate that stops a run and names nobody parks it. Every
# gate must declare a BOUNCE_TARGET inside the closed enum, and finalize's
# HARD_GATE_TO_BOUNCE must cover every hard check it runs.
BOUNCE="$(python3 -I - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path(".").resolve()))
from gates import _lib
from gates import finalize as fin

bad = []
for mod in _lib.iter_gate_modules():
    t = getattr(mod, "BOUNCE_TARGET", None)
    if t not in _lib.BOUNCE_TARGETS:
        bad.append(f"{mod.GATE_ID}: BOUNCE_TARGET={t!r}")

ran = {r["name"] for r in fin.run_all([], use_gh=False)}
mapped = set(fin.HARD_GATE_TO_BOUNCE)
if ran != mapped:
    bad.append(f"finalize checks {sorted(ran)} map to {sorted(mapped)}")
for hid, row in fin.HARD_GATE_TO_BOUNCE.items():
    if row["bounce_to"] not in _lib.BOUNCE_TARGETS:
        bad.append(f"finalize {hid}: bounce_to={row['bounce_to']!r}")
    if not row.get("reject_reason"):
        bad.append(f"finalize {hid}: no reject_reason")

# An override outside the enum must fall back to the module default. A bounce
# to a role nobody runs is a bounce into the void.
class _Mod:
    GATE_ID = "G1"
    BOUNCE_TARGET = "dev"

r = _lib.GateResult(gate="G1", passed=False, detail={"bounce_to": "the-void"})
if _lib.resolve_bounce(_Mod, r) != "dev":
    bad.append("resolve_bounce let an off-enum override through")
r2 = _lib.GateResult(gate="G1", passed=False, detail={"bounce_to": "plan"})
if _lib.resolve_bounce(_Mod, r2) != "plan":
    bad.append("resolve_bounce ignored a valid override")

print("ok" if not bad else "; ".join(bad))
PY
)"
if [ "$BOUNCE" = "ok" ]; then
  ok "every gate names a BOUNCE_TARGET; finalize routes all hard checks"
else
  bad "bounce routing incomplete: $BOUNCE"
fi

# The routing has to come out of the tool, not only live in a constant. A gate
# that fails must print an addressee, and finalize must name the first failure's
# reject_reason and bounce_to.
BT="$(mktemp -d)"
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase P0 --actor dev \
  --action task_started --data '{"issue_key":"K","agent":"dev","role":"dev"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase P2 --actor dev \
  --action code_changed --data '{"issue_key":"K","files":["a.py"],"diff_stat":"x"}' >/dev/null 2>&1
G3JSON="$(python3 -I gates/g03_metadata_writeback.py --workspace "$BT" --json 2>/dev/null || true)"
if printf '%s' "$G3JSON" | grep -q '"bounce_to": *"dev"'; then
  ok "a failing gate emits its bounce_to"
else
  bad "a failing gate emits no bounce_to: $(printf '%s' "$G3JSON" | tr -d '\n' | head -c 160)"
fi
FJSON="$(python3 -I gates/finalize.py --workspace "$BT" --no-gh --json 2>/dev/null || true)"
if printf '%s' "$FJSON" | grep -q '"bounce_to": *"dev"' && printf '%s' "$FJSON" | grep -q '"reject_reason"'; then
  ok "a failing finalize run names reject_reason and bounce_to"
else
  bad "finalize emits no routing: $(printf '%s' "$FJSON" | tr -d '\n' | head -c 200)"
fi
rm -rf "$BT"

# The human escape hatch. A gate that misjudges would deadlock the whole
# issue, so a person can override one — on the record, with an expiry. The
# gate's own verdict is never rewritten; the override rides alongside it.
BT="$(mktemp -d)"
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase P2 --actor dev \
  --action code_changed --data '{"issue_key":"K","files":["a.py"],"diff_stat":"x"}' >/dev/null 2>&1

# An override with no end date is a permanent hole wearing an escape hatch's
# clothes, so the writer requires expires_at and the CLI insists on a future one.
if python3 -I tools/trace_writer.py emit --workspace "$BT" --phase M-1 --actor human \
    --action gate_bypass_set --data '{"gate":"G3","reason":"x","by":"nachuan","evidence":"HUM-1"}' >/dev/null 2>&1; then
  bad "trace_writer accepted a bypass with no expires_at"
else
  ok "trace_writer requires an expiry on a bypass"
fi

bash bin/gate-bypass set QUANT-1 --gate G3 --reason "comment API down; HUM-2" \
    --by nachuan --evidence "HUM-2" --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1 \
  && ok "gate-bypass records the override" || bad "gate-bypass set failed"

BJ="$(python3 -I gates/g03_metadata_writeback.py --workspace "$BT" --json 2>/dev/null || true)"
if printf '%s' "$BJ" | grep -q '"effective": *"pass"' && printf '%s' "$BJ" | grep -q '"passed": *false'; then
  ok "a live bypass unblocks without rewriting the gate's verdict"
else
  bad "bypass did not take effect correctly: $(printf '%s' "$BJ" | tr -d '\n' | head -c 200)"
fi

if bash bin/gate-bypass set QUANT-1 --gate G3 --reason "x" --by nachuan \
     --evidence "HUM-1" --expires-at 2000-01-01 --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  bad "gate-bypass accepted an expiry already in the past"
else
  ok "gate-bypass refuses a stale expiry"
fi

if bash bin/gate-bypass set QUANT-1 --gate G3 --by nachuan \
     --evidence "HUM-1" --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  bad "gate-bypass accepted an override with no reason"
else
  ok "gate-bypass refuses an override with no reason"
fi

bash bin/gate-bypass clear QUANT-1 --gate G3 --by nachuan \
    --workspace "$BT" --no-metadata >/dev/null 2>&1
BJ="$(python3 -I gates/g03_metadata_writeback.py --workspace "$BT" --json 2>/dev/null || true)"
if printf '%s' "$BJ" | grep -q '"effective": *"fail"'; then
  ok "a cleared bypass stops applying"
else
  bad "a cleared bypass still applies"
fi

# --gate accepts both spellings of a hard check, and `live_bypass` matches the
# recorded name exactly. A set under one and a clear under the other therefore
# revoked nothing while telling the operator it had — the deadlock this tool
# exists to break, left in place by the tool meant to break it.
bash bin/gate-bypass set QUANT-1 --gate H3 --reason "metadata path down" \
    --by nachuan --evidence "HUM-5" --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1
bash bin/gate-bypass clear QUANT-1 --gate metadata_complete --by nachuan \
    --workspace "$BT" --no-metadata >/dev/null 2>&1
BJ="$(python3 -I gates/finalize.py --workspace "$BT" --no-gh --json 2>/dev/null || true)"
if printf '%s' "$BJ" | grep -q 'metadata path down'; then
  bad "clearing under the route name left the waiver live"
else
  ok "set and clear agree across the two spellings of a hard check"
fi

bash bin/gate-bypass set QUANT-1 --gate metadata_complete --reason "route name form" \
    --by nachuan --evidence "HUM-6" --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1
bash bin/gate-bypass clear QUANT-1 --gate H3 --by nachuan \
    --workspace "$BT" --no-metadata >/dev/null 2>&1
BJ="$(python3 -I gates/finalize.py --workspace "$BT" --no-gh --json 2>/dev/null || true)"
if printf '%s' "$BJ" | grep -q 'route name form'; then
  bad "clearing under the check id left the waiver live"
else
  ok "clearing under the check id revokes a waiver recorded under the route name"
fi

# A gate name nothing will honour writes a bypass nothing will read, while the
# command prints success. The operator walks away thinking the deadlock broke.
if bash bin/gate-bypass set QUANT-1 --gate g3 --reason "typo" --by nachuan \
     --evidence "HUM-7" --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  bad "gate-bypass accepted a gate name outside the known set"
else
  ok "gate-bypass refuses a gate name it cannot honour"
fi
if bash bin/gate-bypass set QUANT-1 --gate G99 --reason "typo" --by nachuan \
     --evidence "HUM-7" --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  bad "gate-bypass accepted G99"
else
  ok "gate-bypass refuses an unknown G id"
fi

# The metadata half is the copy a *person* skimming the issue reads, and it is
# one upserted key per class of record. Today the value is a single object, so
# a second waiver overwrites the first: the record shows one live override
# while `finalize` reports two. The key name stays (`archery_approvals` is the
# one the issue record already uses) — it is the *value* that has to carry the
# whole live set. `bin/mc metadata` exposes no read, so the value is projected
# back out of the trace the command has just appended to. Its own workspace:
# these writes are deliberately live, and they would otherwise be read as
# waivers by the expiry fixtures that follow on $BT.
MT="$(mktemp -d)"
MS="$(mktemp -d)"
cat > "$MS/multica" <<'STUB'
#!/usr/bin/env bash
log="$(dirname "$0")/writes.log"
key=""; val=""
while [ $# -gt 0 ]; do
  case "$1" in
    --key)   key="${2:-}"; shift 2 ;;
    --value) val="${2:-}"; shift 2 ;;
    *) shift ;;
  esac
done
printf '%s\t%s\n' "$key" "$val" >> "$log"
exit 0
STUB
chmod +x "$MS/multica"

MULTICA_BIN="$MS/multica" bash bin/gate-bypass set QUANT-1 --gate G3 --reason "first" \
  --by nachuan --evidence "HUM-8" --expires-at 2099-12-31 --workspace "$MT" >/dev/null 2>&1
MULTICA_BIN="$MS/multica" bash bin/gate-bypass set QUANT-1 --gate H3 --reason "second" \
  --by nachuan --evidence "HUM-9" --expires-at 2099-12-31 --workspace "$MT" >/dev/null 2>&1
MARK="$(grep -E '^gate_bypass\b' "$MS/writes.log" 2>/dev/null | tail -1 | cut -f2-)"
if printf '%s' "$MARK" | grep -q 'G3' && printf '%s' "$MARK" | grep -q 'H3'; then
  ok "every live waiver is in the metadata marker"
else
  bad "the metadata marker lost a live waiver: ${MARK:-<nothing written>}"
fi

MULTICA_BIN="$MS/multica" bash bin/prod-approve grant QUANT-1 --operation backfill \
  --by nachuan --reason "first" --ticket T-1 --expires-at 2099-12-31 --workspace "$MT" >/dev/null 2>&1
MULTICA_BIN="$MS/multica" bash bin/prod-approve grant QUANT-1 --operation prod_ddl \
  --by nachuan --reason "second" --ticket T-2 --expires-at 2099-12-31 --workspace "$MT" >/dev/null 2>&1
MARK="$(grep -E '^archery_approvals\b' "$MS/writes.log" 2>/dev/null | tail -1 | cut -f2-)"
if printf '%s' "$MARK" | grep -q 'backfill' && printf '%s' "$MARK" | grep -q 'prod_ddl'; then
  ok "every live approval is in the metadata marker"
else
  bad "the metadata marker lost a live approval: ${MARK:-<nothing written>}"
fi
rm -rf "$MS" "$MT"

# An expired bypass is history, not permission. Written straight onto the
# trace rather than through `emit`, because that is what the record of a
# waiver that was live when it was written and has since lapsed looks like:
# `emit` refuses a past-dated expiry on purpose, and the read side still has
# to treat one as history rather than as a hole.
python3 -I - "$BT" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1]) / ".multica" / "task" / "execution_trace.jsonl"
p.parent.mkdir(parents=True, exist_ok=True)
seq = 1
if p.is_file():
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            seq = max(seq, int(json.loads(line).get("seq", 0)) + 1)
        except Exception:
            pass
ev = {"ts": "2020-01-01T00:00:00+0000", "seq": seq, "phase": "M-1", "actor": "human",
      "action": "gate_bypass_set",
      "data": {"gate": "G3", "reason": "stale", "by": "nachuan",
               "evidence": "HUM-3", "expires_at": "2020-01-01"}}
with p.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")
PY
BJ="$(python3 -I gates/g03_metadata_writeback.py --workspace "$BT" --json 2>/dev/null || true)"
if printf '%s' "$BJ" | grep -q '"effective": *"fail"'; then
  ok "an expired bypass does not apply"
else
  bad "an expired bypass still applies"
fi

# finalize has to surface whatever is in force: an override nobody sees is a hole.
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase M-1 --actor human \
  --action gate_bypass_set --data '{"gate":"H3","reason":"metadata path down","by":"nachuan","evidence":"HUM-4","expires_at":"2099-12-31"}' >/dev/null 2>&1
FJSON="$(python3 -I gates/finalize.py --workspace "$BT" --no-gh --json 2>/dev/null || true)"
if printf '%s' "$FJSON" | grep -q '"live_bypasses"' && printf '%s' "$FJSON" | grep -q 'metadata path down'; then
  ok "finalize surfaces a live bypass with who and why"
else
  bad "finalize hid a live bypass: $(printf '%s' "$FJSON" | tr -d '\n' | head -c 200)"
fi
rm -rf "$BT"

# High-risk production operations. G10 keeps a PR off main; it says nothing
# about backfill, a production DDL, a merge to a release branch, a recalc,
# live-trading config, or a write to a production store. Those need a person
# to have said yes first — and the approval has to come before the action.
BT="$(mktemp -d)"
PA=bin/prod-approve

if bash "$PA" check backfill --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  bad "prod-approve check passed with no approval on record"
else
  ok "prod-approve check refuses an unapproved operation"
fi

if bash "$PA" grant QUANT-1 --operation drop_all --by nachuan --reason "x" \
     --ticket HUM-1 --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  bad "prod-approve accepted an operation outside the closed set"
else
  ok "prod-approve refuses an unenumerated operation"
fi

if bash "$PA" grant QUANT-1 --operation backfill --by nachuan --reason "x" \
     --ticket HUM-1 --expires-at 2000-01-01 --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  bad "prod-approve accepted an approval already expired"
else
  ok "prod-approve refuses a stale expiry"
fi

bash "$PA" grant QUANT-1 --operation backfill --by nachuan \
    --reason "rerun of the 2026-10-01 window" --ticket HUM-4 \
    --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1 \
  && ok "prod-approve grants a recorded approval" || bad "prod-approve grant failed"

if bash "$PA" check backfill --workspace "$BT" --no-metadata >/dev/null 2>&1; then
  ok "prod-approve check passes a granted approval"
else
  bad "prod-approve check did not see the approval it just granted"
fi

python3 -I tools/trace_writer.py emit --workspace "$BT" --phase M-1 --actor dev \
  --action prod_op_executed --data '{"issue_key":"K","operation":"backfill","target":"positions/x","exit_code":0}' >/dev/null 2>&1
if python3 -I gates/g18_prod_op_approval.py --workspace "$BT" >/dev/null 2>&1; then
  ok "G18 accepts a pre-authorised production operation"
else
  bad "G18 refused an operation that was approved first"
fi

# The order is the point: permission written after the fact is not permission.
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase M-1 --actor dev \
  --action prod_op_executed --data '{"issue_key":"K","operation":"prod_ddl","target":"public.orders","exit_code":0}' >/dev/null 2>&1
G18="$(python3 -I gates/g18_prod_op_approval.py --workspace "$BT" 2>&1 || true)"
if printf '%s' "$G18" | grep -q "prod_ddl ran with no human approval"; then
  ok "G18 refuses a production operation nobody approved"
else
  bad "G18 let an unapproved production operation through"
fi

bash "$PA" grant QUANT-1 --operation prod_ddl --by nachuan --reason "late" \
    --ticket HUM-5 --expires-at 2099-12-31 --workspace "$BT" --no-metadata >/dev/null 2>&1
G18="$(python3 -I gates/g18_prod_op_approval.py --workspace "$BT" 2>&1 || true)"
if printf '%s' "$G18" | grep -q "before its approval"; then
  ok "G18 refuses an approval written after the operation"
else
  bad "G18 accepted a retroactive approval: $(printf '%s' "$G18" | tr -d '\n' | head -c 160)"
fi
rm -rf "$BT"

# The close-out's honesty declarations. A finalize that says how hard the
# evidence is must not be able to lie about it: `full` has to be earned, and
# an AC nobody could judge is a reject, not a pass.
HONESTY="$(python3 -I - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, ".")
from gates import finalize as fin

bad = []

def ev(action, actor, seq, **data):
    return {"action": action, "actor": actor, "phase": "P6", "seq": seq, "data": data}

# H6: an open pre_dev/parallel item blocks; a closed one and a later-phase
# item do not.
open_todo = ev("writeback", "plan", 1, field="kb_writeback_todo",
               value='[{"phase":"pre_dev","topic":"vol","actual_path":""}]',
               target="K", issue_id="K")
if fin.check_kb_writeback_complete([open_todo])["passed"]:
    bad.append("H6 passed an open KB writeback item")
closed = ev("writeback", "plan", 1, field="kb_writeback_todo",
            value='[{"phase":"pre_dev","topic":"vol","actual_path":"docs/vol.md"}]',
            target="K", issue_id="K")
if not fin.check_kb_writeback_complete([closed])["passed"]:
    bad.append("H6 failed a closed KB writeback item")
later = ev("writeback", "plan", 1, field="kb_writeback_todo",
           value='[{"phase":"post_dev","topic":"x","actual_path":""}]',
           target="K", issue_id="K")
if not fin.check_kb_writeback_complete([later])["passed"]:
    bad.append("H6 failed a later-phase KB item that is not this close-out's debt")

# H7: the wash-trade. Claiming no delivery while a merge is on the books is
# two facts that cannot both be true.
claim = ev("writeback", "orchestrator", 1, field="contract_terminal_intent",
           value="cancelled", target="K", issue_id="K")
if not fin.check_terminal_intent_consistency([claim])["passed"]:
    bad.append("H7 failed a clean terminal intent")
merge = ev("pr_merged", "dev", 2, url="https://github.com/o/r/pull/9",
           merge_commit_sha="deadbeef")
if fin.check_terminal_intent_consistency([claim, merge])["passed"]:
    bad.append("H7 passed a wash-trade")
if fin.check_terminal_intent_consistency(
        [claim, ev("code_changed", "dev", 2, files=["a.py"], diff_stat="x")])["passed"]:
    bad.append("H7 passed code under a no-delivery claim")

# verification_level is derived, never assumed. A `full` that was not earned
# destroys the audit trail.
review = ev("review_verdict", "review", 1, verdict="approved",
            findings_count=0, must_fix_count=0)
test = ev("test_run", "test", 2, cmd="pytest", exit_code=0,
          log_path="l", test_count=1, failed_count=0)
if fin.verification_level([])[0] != "description_only":
    bad.append("empty trace is not description_only")
if fin.verification_level([merge])[0] != "merge_only":
    bad.append("merge with no review is not merge_only")
if fin.verification_level([review])[0] == "full":
    bad.append("an approved review with no passing test was called full")
if fin.verification_level([review, test])[0] != "full":
    bad.append("an approved review and a passing test was not called full")

# mode is what the trace shows, not a flag someone sets.
if fin.mode_of([]) != "legacy_reconcile":
    bad.append("no plan is not legacy_reconcile")
if fin.mode_of([ev("plan_finalized", "plan", 1, delivery_mode="complete_single_turn",
                   recommended_mode="complete_single_turn", total_estimate_min=30,
                   iteration_count=1)]) != "strict":
    bad.append("a planned delivery is not strict")

# unclear = reject. An AC nobody could judge needs more evidence, not a pass.
if fin.ac_rollup([])["passed"]:
    bad.append("an empty AC set passed")
if fin.ac_rollup([{"ac_id": "A1", "verdict": "unclear", "reason": "?",
                   "evidence_ref": "c1"}])["passed"]:
    bad.append("an unclear AC passed")
if fin.ac_rollup([{"ac_id": "A1", "verdict": "pass", "reason": "x",
                   "evidence_ref": "见上文"}])["passed"]:
    bad.append("an AC with a see-above evidence_ref passed")
if not fin.ac_rollup([{"ac_id": "A1", "verdict": "pass", "reason": "x",
                       "evidence_ref": "mr0"}])["passed"]:
    bad.append("a judged AC with a real evidence_ref did not pass")

# Several failures at once: the routing names the one that explains what went
# wrong, not merely the first in the list.
fails = [{"name": "H2", "passed": False}, {"name": "H7", "passed": False}]
if fin.first_failure(fails)["name"] != "H7":
    bad.append("a wash-trade routed to the reviewer instead of the orchestrator")

print("ok" if not bad else "; ".join(bad))
PY
)"
if [ "$HONESTY" = "ok" ]; then
  ok "finalize: H6/H7, derived verification_level, unclear=reject, severity routing"
else
  bad "finalize honesty checks: $HONESTY"
fi

# --- batch 4a · 证据按窗裁: seq 窗 / phase 窗 / 结论性 / 去重 ----------------
# 证据不裁窗是假绿假红的系统源。一条陈旧的 pass 给新代码背书，一个 phase 借
# 另一个 phase 的 action 过关，重复和失败的证据凑数——三处都是全 run 一锅数。
WINDOW_A="$(python3 -I - <<'PY'

import sys
sys.path.insert(0, ".")
from gates import g07_verdict_external as g7
from gates import g08_phase_sequence as g8
from gates import g06_ac_completeness as g6

bad = []

def ev(action, actor, seq, phase="P5", **data):
    return {"action": action, "actor": actor, "phase": phase, "seq": seq, "data": data}

# G7 · 陈旧 pass 不得给后面背书。测试和审批都在 code_changed 之前，
# 声称通过的 iteration_completed 在之后——那是旧代码的证据。
stale = [
    ev("test_run", "test", 1, phase="P3", cmd="pytest", exit_code=0,
       log_path="t.log", test_count=3, failed_count=0),
    ev("review_verdict", "review", 2, phase="P4", verdict="approved",
       findings_count=0, must_fix_count=0),
    ev("code_changed", "dev", 3, phase="P2", files=["a.py"], diff_stat="1"),
    ev("iteration_completed", "dev", 4, phase="P5", verdict="pass",
       iteration_count=1),
]
if g7.check(stale).passed:
    bad.append("G7 let a pre-change test vouch for post-change code")

# 同一条轨迹，证据在 code_changed 之后——这才是当前代码的证据，必须过。
fresh = [
    ev("code_changed", "dev", 1, phase="P2", files=["a.py"], diff_stat="1"),
    ev("test_run", "test", 2, phase="P3", cmd="pytest", exit_code=0,
       log_path="t.log", test_count=3, failed_count=0),
    ev("review_verdict", "review", 3, phase="P4", verdict="approved",
       findings_count=0, must_fix_count=0),
    ev("iteration_completed", "dev", 4, phase="P5", verdict="pass",
       iteration_count=1),
]
if not g7.check(fresh).passed:
    bad.append("G7 refused a pass backed by post-change test and review")

# plan_reviewed 是计划评审，不是工作通过声称——不该被要求 test_run + review 背书。
plan_only = [
    ev("plan_reviewed", "orchestrator", 1, phase="P2", verdict="approved",
       findings_count=0, must_fix_count=0),
]
if not g7.check(plan_only).passed:
    bad.append("G7 demanded test+review backing for a plan review")

# G8 · phase 借用。P3 的 test_run 兼职 P4，P7 的 phase_completed 自证。
borrow = [
    ev("test_run", "test", 1, phase="P3", cmd="pytest", exit_code=0,
       log_path="t.log", test_count=1, failed_count=0),
    ev("phase_completed", "dev", 2, phase="P4"),
    ev("iteration_completed", "dev", 3, phase="P5", verdict="pass",
       iteration_count=1),
    ev("handoff_enqueued", "dev", 4, phase="P6", next_agent="review",
       reason="review it"),
    ev("phase_completed", "finalize", 5, phase="P7"),
]
if g8.check(borrow).passed:
    bad.append("G8 let P3 evidence satisfy P4 and phase_completed self-certify P7")

# 每个 phase 自己出证据——这才是阶梯。
own = [
    ev("plan_drafted", "plan", 1, phase="P1", path="p.md", sections=3, ac_count=1),
    ev("code_changed", "dev", 2, phase="P2", files=["a.py"], diff_stat="1"),
    ev("test_run", "test", 3, phase="P3", cmd="pytest", exit_code=0,
       log_path="t.log", test_count=1, failed_count=0),
    ev("review_verdict", "review", 4, phase="P4", verdict="approved",
       findings_count=0, must_fix_count=0),
    ev("iteration_completed", "dev", 5, phase="P5", verdict="pass",
       iteration_count=1),
    ev("handoff_enqueued", "dev", 6, phase="P6", next_agent="review",
       reason="review it"),
    ev("writeback", "finalize", 7, phase="P7", field="status_done",
       value="done", target="multica", issue_id="K"),
]
if not g8.check(own).passed:
    bad.append("G8 refused a ladder whose phases each carry their own evidence")

# G6 · 证据要结论、去重、且在 PR 之前。两条失败 + 一条重复 + 一条 PR 之后补的
# 凑成 ac_count=3，那是半交付被当整交付。
plan = ev("plan_drafted", "dev", 1, phase="P1", path="p.md", sections=5, ac_count=3)
fail1 = ev("test_run", "test", 2, phase="P3", cmd="pytest", exit_code=1,
           log_path="t.log", test_count=3, failed_count=3)
fail2 = ev("test_run", "test", 3, phase="P3", cmd="pytest", exit_code=1,
           log_path="t.log", test_count=3, failed_count=3)
pr = ev("pr_created", "dev", 4, phase="P6", url="https://x/pr/1",
        target_branch="develop", source_branch="f", sha="abc")
late = ev("test_run", "test", 5, phase="P3", cmd="pytest", exit_code=0,
          log_path="t.log", test_count=3, failed_count=0)
if g6.check([plan, fail1, fail2, pr, late]).passed:
    bad.append("G6 counted failing and duplicate evidence and a post-PR backfill")

# 三条真正结论、互不重复、都在 PR 之前——必须过。
good = [
    plan,
    ev("test_run", "test", 2, phase="P3", cmd="pytest", exit_code=0,
       log_path="t.log", test_count=3, failed_count=0),
    ev("review_verdict", "review", 3, phase="P4", verdict="approved",
       findings_count=0, must_fix_count=0),
    ev("iteration_completed", "dev", 4, phase="P5", verdict="pass",
       iteration_count=1),
    ev("pr_created", "dev", 5, phase="P6", url="https://x/pr/1",
       target_branch="develop", source_branch="f", sha="abc"),
]
if not g6.check(good).passed:
    bad.append("G6 refused three conclusive distinct pre-PR evidence points")

# blocked_set ac_partial_needs_split 是明写的逃生口，不是装饰。
blocked = [
    plan, fail1, fail2,
    ev("blocked_set", "dev", 4, phase="P7", reason_code="ac_partial_needs_split",
       evidence="only 8 of 24 combos landed"),
    ev("pr_created", "dev", 5, phase="P6", url="https://x/pr/1",
       target_branch="develop", source_branch="f", sha="abc"),
]
if not g6.check(blocked).passed:
    bad.append("G6 refused the documented ac_partial_needs_split escape")

print("ok" if not bad else "; ".join(bad))

PY
)"
if [ "$WINDOW_A" = "ok" ]; then
  ok "windowed evidence: G7 seq / G8 phase / G6 conclusive+distinct+pre-PR"
else
  bad "windowed evidence (batch 4a): $WINDOW_A"
fi

# --- batch 4b · escalate 窗 / 撞墙收尾 / ctx 归属 --------------------------
# escalate 是给「打到上限的那几次」的决定，不是整条轨迹的免检牌；撞墙收尾
# 认得出工作；ctx 要认这一个 issue，工具进程不是待判角色。
WINDOW_B="$(python3 -I - <<'PY'

import sys
sys.path.insert(0, ".")
from gates import g05_loop_breaker as g5
from gates import g01_task_type as g1
from gates import g17_ctx_coverage as g17
from gates import verdict as vd

bad = []

def ev(action, actor, seq, phase="P5", **data):
    return {"action": action, "actor": actor, "phase": phase, "seq": seq, "data": data}

# G5 · 一次早期 escalate 不得永久关掉三振。它是给「已经打到上限的那几次」
# 的决定，不是给整条轨迹的免检牌。
early_escalate = [
    ev("escalate_request", "orchestrator", 1, phase="P0", reason="infra_unavailable",
       detail="runner is down"),
    ev("iteration_completed", "dev", 2, phase="P5", verdict="fail", round=1),
    ev("iteration_completed", "dev", 3, phase="P5", verdict="fail", round=2),
    ev("iteration_completed", "dev", 4, phase="P5", verdict="fail", round=3),
    ev("iteration_completed", "dev", 5, phase="P5", verdict="fail", round=4),
    ev("iteration_completed", "dev", 6, phase="P5", verdict="fail", round=5),
    ev("iteration_completed", "dev", 7, phase="P5", verdict="fail", round=6),
]
if g5.check(early_escalate).passed:
    bad.append("G5 let an early escalate disarm three-strike for good")

# 打到上限时才escalate——这是正确的决定，必须过。
on_time = [
    ev("iteration_completed", "dev", 1, phase="P5", verdict="fail", round=1),
    ev("iteration_completed", "dev", 2, phase="P5", verdict="fail", round=2),
    ev("iteration_completed", "dev", 3, phase="P5", verdict="fail", round=3),
    ev("escalate_request", "dev", 4, phase="P7", reason="loop_limit",
       detail="three strikes"),
    ev("iteration_completed", "dev", 5, phase="P5", verdict="fail", round=4),
]
if not g5.check(on_time).passed:
    bad.append("G5 refused an escalate raised at the limit")

# attempt 字段不是整数时按 trace_writer 的口径忽略，不能炸门，也不能当数。
mixed = [
    ev("retry_attempt", "dev", 1, phase="P5", operation="uv sync", attempt=1),
    ev("retry_attempt", "dev", 2, phase="P5", operation="uv sync", attempt="2"),
    ev("retry_attempt", "dev", 3, phase="P5", operation="uv sync", attempt=True),
]
try:
    r = g5.check(mixed)
    if r.passed:
        bad.append("G5 counted a bool attempt as a strike and passed")
except Exception as exc:
    bad.append(f"G5 crashed on a non-integer attempt: {exc!r}")

# G1 · blocked/escalated 收尾是「认得出工作」的，不是 unknown。撞墙也是结论。
blocked_run = [
    ev("task_started", "orchestrator", 1, phase="P0", issue_key="QUANT-1",
       agent="dev", role="dev"),
    ev("blocked_set", "dev", 2, phase="P7", reason_code="infra_unavailable",
       evidence="no runner"),
    ev("escalate_request", "orchestrator", 3, phase="P7", reason="loop_limit"),
]
if not g1.check(blocked_run).passed:
    bad.append("G1 refused a blocked run as unidentified work")
if g1.infer_task_type(blocked_run) == "unknown":
    bad.append("G1 inferred unknown for a run that ended blocked")

# verdict.py 是同一规则的第二份实现，两份必须同判。
if vd.infer_task_type(blocked_run) != g1.infer_task_type(blocked_run):
    bad.append("verdict.py and G1 disagree on the type of a blocked run")

# 真的什么都没有——那才是 unknown。
if g1.check([ev("context_read", "dev", 1, phase="P0", path="x")]).passed:
    bad.append("G1 passed a trace with no identifying work at all")

# G17 · ctx 要认这一个 issue，不是目录里第一份带 issue 键的 json。
import json, tempfile, os
from pathlib import Path as P
td = tempfile.mkdtemp()
os.makedirs(P(td) / "issue-context")
other = {"issue": {"key": "QUANT-OTHER"}, "summary": {"per_agent": {}}, "agents": {}}
mine = {"issue": {"key": "QUANT-901"}, "summary": {"per_agent": {}}, "agents": {}}
(P(td) / "issue-context" / "a-other.json").write_text(json.dumps(other), encoding="utf-8")
(P(td) / "issue-context" / "b-mine.json").write_text(json.dumps(mine), encoding="utf-8")

work = [
    ev("task_started", "orchestrator", 1, phase="P0", issue_key="QUANT-901",
       agent="dev", role="dev"),
]
doc = g17._find_ctx(td, work)
if not doc or (doc.get("issue") or {}).get("key") != "QUANT-901":
    bad.append("G17 picked up another issue's ctx document")

# ocr 是二审进程，没有 ctx 段；判它「没写」是把工具当角色。dev 写了 judgement，
# 所以这条红了就只能是 ocr 被点名。
td2 = tempfile.mkdtemp()
os.makedirs(P(td2) / "issue-context")
wrote = {"issue": {"key": "QUANT-901"},
         "summary": {"per_agent": {"dev": "changed a.py"}},
         "agents": {"dev": {"notes": [{"text": "did the thing"}]}}}
(P(td2) / "issue-context" / "mine.json").write_text(json.dumps(wrote), encoding="utf-8")
ocr_verdict = [
    ev("task_started", "orchestrator", 1, phase="P0", issue_key="QUANT-901",
       agent="dev", role="dev"),
    ev("code_changed", "dev", 2, phase="P2", files=["a.py"], diff_stat="1"),
    ev("review_verdict", "ocr", 3, phase="P4", verdict="approved_with_caveats",
       findings_count=4, must_fix_count=0),
]
r = g17.check(ocr_verdict, workspace=td2)
if not r.passed:
    bad.append(f"G17 demanded a ctx judgement from ocr: {r.evidence[:80]}")

print("ok" if not bad else "; ".join(bad))

PY
)"
if [ "$WINDOW_B" = "ok" ]; then
  ok "windowed evidence: G5 escalate-at-the-limit / G1 blocked-identified / G17 issue+actor"
else
  bad "windowed evidence (batch 4b): $WINDOW_B"
fi

# --- batch 4c · merge 声明对照 / 送达关联 / 派工计数 / 分支按 PR ----------------
# 声明要对照真的那一次 merge；送达要关联到这一单；一次 handoff 派一个任务；
# 分支只要求删掉真合掉的那条。
WINDOW_C="$(python3 -I - <<'PY'

import sys, json
sys.path.insert(0, ".")
from gates import g02_pr_lifecycle as g2
from gates import g20_dispatch_mention as g20
from gates import g23_assignment_dispatched as g23
from gates import g27_branch_cleaned as g27

bad = []

def ev(action, actor, seq, phase="P5", **data):
    return {"action": action, "actor": actor, "phase": phase, "seq": seq, "data": data}

pr = ev("pr_created", "dev", 1, phase="P6", url="https://x/pr/1",
        target_branch="develop", source_branch="f", sha="abc")
test = ev("test_run", "test", 2, phase="P3", cmd="pytest", exit_code=0,
          log_path="t", test_count=1, failed_count=0)

# G2 · #49 phase_completed 自证不是 PR 之后的实证。
if g2.check([pr, ev("phase_completed", "dev", 2, phase="P7")]).passed:
    bad.append("G2 let a bare phase_completed stand as post-PR evidence")

# G2 · #145 规范收尾 status_done=done / issue_status=done 是 merge 声明。
for fld in ("status_done", "issue_status"):
    wb = ev("writeback", "finalize", 3, phase="P7", field=fld, value="done",
            target="multica", issue_id="K")
    if g2.check([pr, test, wb]).passed:
        bad.append(f"G2 did not treat {fld}=done as a merge claim")

# G2 · #146 没有 pr_created 也要跑 merge 声明规则。
wb_sha = ev("writeback", "finalize", 1, phase="P7", field="merge_commit_sha",
            value="deadbeef", target="multica", issue_id="K")
if g2.check([wb_sha]).passed:
    bad.append("G2 skipped the merge-claim rule when there is no pr_created")

# G2 · #147 声明要对照真的那一次 merge，不是「有过一次 merge」。
pr_a = ev("pr_created", "dev", 1, phase="P6", url="https://x/pr/1",
          target_branch="develop", source_branch="a", sha="aaa")
merged_b = ev("pr_merged", "orchestrator", 2, phase="P7", url="https://x/pr/2",
              merge_commit_sha="bbb")
claim_a = ev("writeback", "dev", 3, phase="P7", field="merge_commit_sha",
             value="aaa", target="multica", issue_id="K")
if g2.check([pr_a, merged_b, claim_a, test]).passed:
    bad.append("G2 accepted a merge sha of a PR that never merged")

# 对照上了就必须过。
merged_a = ev("pr_merged", "orchestrator", 4, phase="P7", url="https://x/pr/1",
              merge_commit_sha="aaa")
if not g2.check([pr_a, merged_b, test, merged_a, claim_a]).passed:
    bad.append("G2 refused a merge sha that matches a real pr_merged")

# G20 · #107 无 comment id 时，别处的 writeback 不得替这一单送达；
#        #3 子串不算精确。
h1 = ev("handoff_enqueued", "orchestrator", 1, phase="P6", next_agent="dev",
        reason="do it")
unrelated = ev("writeback", "plan", 2, phase="P7", field="comment",
               value="totally-unrelated-note", target="multica", issue_id="K")
if g20.check([h1, unrelated]).passed:
    bad.append("G20 let an unrelated writeback deliver a handoff")
mine = ev("writeback", "orchestrator", 2, phase="P7", field="comment",
          value="c9", target="multica", issue_id="K")
if not g20.check([h1, mine]).passed:
    bad.append("G20 refused the dispatcher's own delivery writeback")

h2 = ev("handoff_enqueued", "orchestrator", 1, phase="P6", next_agent="dev",
        reason="do it", comment="beef")
sub = ev("writeback", "plan", 2, phase="P7", field="comment",
         value="dead-beef-cafe-unrelated", target="multica", issue_id="K")
if g20.check([h2, sub]).passed:
    bad.append("G20 let a substring match count as delivery")

exact = ev("writeback", "plan", 2, phase="P7", field="comment", value="beef",
           target="multica", issue_id="K")
if not g20.check([h2, exact]).passed:
    bad.append("G20 refused an exact comment-id delivery")

# G23 · #111 一次 handoff 不得替两个任务派工；分配之前的 handoff 不算。
alloc = ev("writeback", "plan", 5, phase="P1", field="assignment",
           value=json.dumps({"items": [
               {"task": "T1", "agent": "dev", "brief_ref": "b1"},
               {"task": "T2", "agent": "dev", "brief_ref": "b2"},
           ]}), target="multica", issue_id="K")
one_hand = ev("handoff_enqueued", "orchestrator", 6, phase="P6",
              next_agent="dev", reason="go")
if g23.check([alloc, one_hand]).passed:
    bad.append("G23 let one handoff dispatch two tasks")

early_hand = ev("handoff_enqueued", "orchestrator", 1, phase="P6",
                next_agent="dev", reason="go")
if g23.check([early_hand, alloc]).passed:
    bad.append("G23 counted a handoff from before the allocation")

two_hands = [
    ev("handoff_enqueued", "orchestrator", 6, phase="P6", next_agent="dev",
       reason="go"),
    ev("handoff_enqueued", "orchestrator", 7, phase="P6", next_agent="dev",
       reason="and go"),
]
if not g23.check([alloc] + two_hands).passed:
    bad.append("G23 refused two handoffs for two tasks")

# G23 · #112 坏掉的 assignment 是发现，不是静默跳过。
broken = ev("writeback", "plan", 1, phase="P1", field="assignment",
            value="{not json", target="multica", issue_id="K")
r = g23.check([broken])
if r.passed:
    bad.append("G23 silently skipped a malformed assignment and passed")

# G27 · #113 只要求删掉「真合掉的那条」的分支。
pr1 = ev("pr_created", "dev", 1, phase="P6", url="https://x/pr/1",
         target_branch="develop", source_branch="feat/one", sha="a")
pr2 = ev("pr_created", "dev", 2, phase="P6", url="https://x/pr/2",
         target_branch="develop", source_branch="feat/two", sha="b")
merged1 = ev("pr_merged", "finalize", 3, phase="P7", url="https://x/pr/1",
             merge_commit_sha="m1")
del1 = ev("branch_deleted", "finalize", 4, phase="P7", branch="feat/one",
          url="https://x/pr/1")
r = g27.check([pr1, pr2, merged1, del1])
if not r.passed:
    bad.append("G27 requires every created branch deleted once any PR merges: "
               + r.evidence[:70])

print("ok" if not bad else "; ".join(bad))

PY
)"
if [ "$WINDOW_C" = "ok" ]; then
  ok "windowed evidence: G2 merge-identity / G20 correlate / G23 count / G27 by-PR"
else
  bad "windowed evidence (batch 4c): $WINDOW_C"
fi

# --- batch 4d · 章在证据之后 / 被取代的不计 / 取最新 ----------------------
# phase_completed 不能先盖章后干活；data.phase 胡写不得跳过检查；被重规划
# 取代的 plan、被改口的评审、被补上的 todo，都按最新的那一次算。
WINDOW_D="$(python3 -I - <<'PY'

import sys
sys.path.insert(0, ".")
from gates import g04_checklist_completeness as g4
from gates import g16_plan_feasibility as g16
from gates import finalize as fin

bad = []

def ev(action, actor, seq, phase="P5", **data):
    return {"action": action, "actor": actor, "phase": phase, "seq": seq, "data": data}

# G4 · #88 phase_completed 先、证据后 —— 橡皮章，等活干完了再补章。
r = g4.check([
    ev("phase_completed", "dev", 1, phase="P2"),
    ev("code_changed", "dev", 2, phase="P2", files=["a.py"], diff_stat="1"),
])
if r.passed:
    bad.append("G4 accepted evidence written after phase_completed")

# 证据在先，章在后 —— 这才对。
r = g4.check([
    ev("code_changed", "dev", 1, phase="P2", files=["a.py"], diff_stat="1"),
    ev("phase_completed", "dev", 2, phase="P2"),
])
if not r.passed:
    bad.append("G4 refused evidence that preceded phase_completed")

# G4 · #148 data.phase 是胡写的，整条检查被跳过。event 自己的 phase 才是准的。
bogus = {"action": "phase_completed", "actor": "dev", "phase": "P2", "seq": 1,
         "data": {"phase": "xx", "duration_sec": 1}}
if g4.check([bogus]).passed:
    bad.append("G4 skipped the whole check on a bogus data.phase")

# G16 · #154 被取代的 plan 不该再被计。补救是重规划，而重规划留着旧事件。
r = g16.check([
    ev("plan_finalized", "plan", 1, phase="P1", delivery_mode="bogus",
       recommended_mode="x", total_estimate_min=10, iteration_count=1),
    ev("plan_finalized", "plan", 2, phase="P1",
       delivery_mode="complete_single_turn",
       recommended_mode="complete_single_turn", total_estimate_min=30,
       iteration_count=1),
])
if not r.passed:
    bad.append("G16 graded a superseded plan_finalized: " + r.evidence[:70])

# finalize · #34 verification_level 也要按「每个来源取最新」。改过口的评审
# 不得让后来的 full 成立。
overturned = ev("review_verdict", "review", 1, phase="P4", verdict="approved",
                findings_count=0, must_fix_count=0)
later_no = ev("review_verdict", "review", 2, phase="P4", verdict="needs_changes",
              findings_count=2, must_fix_count=2)
test = ev("test_run", "test", 3, phase="P3", cmd="pytest", exit_code=0,
          log_path="l", test_count=1, failed_count=0)
level, note = fin.verification_level([overturned, later_no, test])
if level == "full":
    bad.append(f"verification_level called an overturned review full ({note})")

# 改口之后又批回来 —— 取最新，必须是 full。
reapproved = ev("review_verdict", "review", 4, phase="P4", verdict="approved",
                findings_count=0, must_fix_count=0)
level2, _ = fin.verification_level([overturned, later_no, test, reapproved])
if level2 != "full":
    bad.append(f"verification_level refused a re-approved review: {level2}")

# finalize · #125 H6 取的是历史并集，todo 一开就永远关不上。
open_then_closed = [
    ev("writeback", "plan", 1, phase="P1", field="kb_writeback_todo",
       value='[{"phase":"pre_dev","topic":"vol","actual_path":""}]',
       target="K", issue_id="K"),
    ev("writeback", "dev", 2, phase="P7", field="kb_writeback_todo",
       value='[{"phase":"pre_dev","topic":"vol","actual_path":"docs/vol.md"}]',
       target="K", issue_id="K"),
]
r = fin.check_kb_writeback_complete(open_then_closed, use_gh=False)
if not r.get("passed"):
    bad.append("H6 never closed a todo the later writeback filled in: "
               + str(r.get("evidence"))[:70])

# 真开着的还得红。
still_open = [
    ev("writeback", "plan", 1, phase="P1", field="kb_writeback_todo",
       value='[{"phase":"pre_dev","topic":"vol","actual_path":""}]',
       target="K", issue_id="K"),
]
r = fin.check_kb_writeback_complete(still_open, use_gh=False)
if r.get("passed"):
    bad.append("H6 passed a todo nobody filled in")

print("ok" if not bad else "; ".join(bad))

PY
)"
if [ "$WINDOW_D" = "ok" ]; then
  ok "windowed evidence: G4 ordering+data.phase / G16 latest plan / finalize latest verdict+todo"
else
  bad "windowed evidence (batch 4d): $WINDOW_D"
fi

# --- batch 5a · 证据写入的健壮性 ------------------------------------------
# 一个坏字节不得打死所有门；action 不是字符串时 checker 要报伤不能自己炸；
# 巨大 seq 不得 OOM；上限按字节不按字符。
BT5="$(mktemp -d)"
WINDOW_E="$(BT5="$BT5" python3 -I - <<'PY'

import sys, json, os
sys.path.insert(0, ".")
from pathlib import Path
from tools import trace_writer as tw

bad = []
td = Path(os.environ.get("BT5", "/tmp/tw-batch5"))
td.mkdir(parents=True, exist_ok=True)
tracedir = td / ".multica" / "task"
tracedir.mkdir(parents=True, exist_ok=True)
p = tracedir / "execution_trace.jsonl"

# #180 一个坏字节不得打死整个读取。坏行跳过，好行照读——这是 read_trace
# 自己写的承诺（「one bad line must not blind every gate」），只是
# read_text 严格解码在承诺兑现之前就先炸了。
good = ('{"ts":"t","seq":1,"phase":"P0","actor":"dev","action":"task_started",'
        '"data":{"issue_key":"K","agent":"dev","role":"dev"}}\n').encode("utf-8")
bad_byte = b'{"ts":"t","seq":2,"phase":"P0","actor":"dev","action":"context_read","data":{"path":"\xff\xfe"}}\n'
p.write_bytes(good + bad_byte)
try:
    evs = tw.read_trace(p)
    if len(evs) < 1:
        bad.append(f"#180 read_trace dropped the good line too: {len(evs)}")
except Exception as exc:
    bad.append(f"#180 read_trace raised {type(exc).__name__} on one bad byte")

# check_trace 同样不许炸——它要报伤，不是跟着一起瞎。
try:
    probs = tw.check_trace(p)
    kinds = {q.get("kind") for q in probs}
    if not probs:
        bad.append("#180 check_trace saw no damage in a trace with a bad byte")
except Exception as exc:
    bad.append(f"#180 check_trace raised {type(exc).__name__} on one bad byte")

# #181 action 不是字符串时，checker 要报伤，不能自己 TypeError。
p.write_text('{"ts":"t","seq":1,"phase":"P0","actor":"dev","action":["x"],"data":{}}\n',
             encoding="utf-8")
try:
    probs = tw.check_trace(p)
    if not any(q.get("kind") for q in probs):
        bad.append("#181 check_trace saw no problem in an action=[] line")
except Exception as exc:
    bad.append(f"#181 check_trace raised {type(exc).__name__} on action=[]")

# #182 一个巨大的 seq 不得让 list(range(...)) 把内存吃光。gap 检查要按
# 「实际出现的 seq」而不是按数值区间铺开。
p.write_text('{"ts":"t","seq":1,"phase":"P0","actor":"dev","action":"task_started",'
             '"data":{"issue_key":"K","agent":"dev","role":"dev"}}\n'
             '{"ts":"t","seq":999999999,"phase":"P0","actor":"dev","action":"context_read",'
             '"data":{"path":"x"}}\n', encoding="utf-8")
import resource
try:
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    probs = tw.check_trace(p)
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    grew = after - before
    if grew > 200_000:  # >200MB resident growth
        bad.append(f"#182 check_trace grew {grew}KB RSS on a large seq")
    if not any(q.get("kind") == "seq_gap" for q in probs):
        bad.append("#182 check_trace did not report the seq gap")
except Exception as exc:
    bad.append(f"#182 check_trace raised {type(exc).__name__} on a large seq")

# #221 上限是字节，不是字符。16K 个中文字 = 48K 字节，不该从 16K 的缝里漏过去。
payload = {"field": "note", "value": "中" * 8000,
           "target": "multica", "issue_id": "K"}
n_chars = len(json.dumps(payload, ensure_ascii=False))
n_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
if n_bytes > tw.MAX_DATA_BYTES >= n_chars:
    try:
        tw._validate_event("P7", "dev", "writeback", payload, strict=True)
        bad.append(f"#221 accepted {n_bytes} bytes because len() said {n_chars} chars")
    except tw.TraceError:
        pass  # correctly refused
    except Exception as exc:
        bad.append(f"#221 raised the wrong error: {type(exc).__name__}")

print("ok" if not bad else "; ".join(bad))

PY
)"
rm -rf "$BT5"
if [ "$WINDOW_E" = "ok" ]; then
  ok "trace_writer survives a bad byte, a non-string action, a large seq; limits by bytes"
else
  bad "trace_writer robustness (batch 5a): $WINDOW_E"
fi

# --- batch 5b · 二审结论可信 ---------------------------------------------
# 「读不出报告」不是「零发现」；上一轮的报告不是本次结论；未知 severity 不
# 降级；一条 finding 只算一次；事件要记所审 range；工具故障不是策略拒绝。
TPRB_PY="$(mktemp)"
cat > "$TPRB_PY" <<'PY'
import sys, json, os, subprocess, tempfile, shutil
from pathlib import Path

bad = []
TPR = Path("bin/third-party-review").resolve()
td = Path(tempfile.mkdtemp())
ws = td / "ws"
(ws / ".multica" / "task").mkdir(parents=True)
repo = td / "repo"
repo.mkdir()
(repo / "a.py").write_text("x = 1\n", encoding="utf-8")

# A fake `ocr`: writes whatever the fixture says, so the script's whole path
# runs without a network or an LLM.
fakebin = td / "bin"
fakebin.mkdir()
ocr = fakebin / "ocr"
ocr.write_text("""#!/usr/bin/env bash
OUT=""
REPO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --output) OUT="${2:-}"; shift 2 ;;
    --repo)   REPO="${2:-}"; shift 2 ;;
    *) shift ;;
  esac
done
if [ -n "$FAKE_OCR_FAIL" ]; then
  echo "fake ocr: simulated tool failure" >&2
  exit 3
fi
if [ -n "$FAKE_OCR_NOWRITE" ]; then
  exit 0
fi
printf '%s' "$FAKE_OCR_JSON" > "$OUT"
printf '%s' "$REPO" > "$FAKE_OCR_REPO_SEEN"
exit 0
""", encoding="utf-8")
ocr.chmod(0o755)

def run(args, env=None):
    e = dict(os.environ)
    e["PATH"] = f"{fakebin}:{e['PATH']}"
    e["QUANT_WORKSPACE"] = str(ws)
    e["FAKE_OCR_REPO_SEEN"] = str(td / "repo-seen")
    if env:
        e.update(env)
    return subprocess.run(["bash", str(TPR), "--issue", "K"] + list(args),
                          capture_output=True, text=True, env=e, cwd=str(repo))

def trace_events():
    # Shared or per-issue: see the note on run() above. Pinned to one
    # filename, this reported "events=[]" as soon as the writer moved.
    out = []
    files = [ws / ".multica" / "task" / "execution_trace.jsonl"]
    per = ws / ".multica" / "task" / "execution_traces"
    if per.is_dir():
        files += sorted(per.glob("*.jsonl"))
    for f in files:
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out

def verdict_event():
    for ev in reversed(trace_events()):
        if ev.get("action") == "review_verdict":
            return ev
    return None

def reset_trace():
    # Only the traces. `ws/.multica/task/` also holds the ocr report this tool writes,
    # and the directory has to survive between cases.
    d = ws / ".multica" / "task"
    for f in list(d.glob("*.jsonl")) + list((d / "execution_traces").glob("*.jsonl")):
        f.unlink(missing_ok=True)

# #29 A report whose findings key is unreadable is a tooling error, not an
# empty review. "Could not parse" and "found nothing" are two facts.
reset_trace()
r = run([], env={"FAKE_OCR_JSON": '{"findings": [{"severity": "critical"}]}'})
if r.returncode != 2:
    bad.append(f"#29 an unreadable findings key exited {r.returncode}, expected 2")

# A genuinely empty review records an approval.
reset_trace()
r = run([], env={"FAKE_OCR_JSON": '{"comments": []}'})
ev = verdict_event()
if r.returncode != 0:
    bad.append(f"#29 an empty review exited {r.returncode}, expected 0")
elif not ev or (ev.get("data") or {}).get("verdict") not in ("approved", "approved_with_caveats"):
    bad.append(f"#29 an empty review did not record an approval: {(ev or {}).get('data')}")

# #108 ocr succeeds but writes no report: the previous round's report is still
# on disk and must not be graded as this round's conclusion.
reset_trace()
(ws / ".multica" / "task" / "ocr-report.json").write_text(
    '{"comments": [{"severity": "critical", "category": "bug"}]}', encoding="utf-8")
r = run([], env={"FAKE_OCR_NOWRITE": "1"})
ev = verdict_event()
if r.returncode != 2 or ev is not None:
    bad.append(f"#108 a run that wrote no report exited {r.returncode} and recorded {ev}")
(ws / ".multica" / "task" / "ocr-report.json").unlink(missing_ok=True)

# #110 An unclassifiable severity must not be downgraded to low. A finding this
# harness cannot place is a blocking one until someone maps it.
reset_trace()
r = run([], env={"FAKE_OCR_JSON": '{"comments": [{"severity": "blocker", "category": "bug"}]}'})
ev = verdict_event()
d = (ev or {}).get("data") or {}
if r.returncode == 0 or d.get("verdict") in ("approved", "approved_with_caveats"):
    bad.append(f"#110 an unknown severity read as approved (rc={r.returncode}, data={d})")

# #111 One finding is one finding. Counting it as a blocking severity and again
# as a blocking category produced must_fix_count > findings_count.
reset_trace()
r = run([], env={"FAKE_OCR_JSON": '{"comments": [{"severity": "critical", "category": "security"}]}'})
d = (verdict_event() or {}).get("data") or {}
if d.get("must_fix_count", 0) > d.get("findings_count", 0):
    bad.append(f"#111 must_fix_count {d.get('must_fix_count')} > findings_count {d.get('findings_count')}")

# #112 The event records which revision was reviewed, so a conclusion cannot be
# attached to a different one.
reset_trace()
r = run(["--from", "main", "--to", "feature"],
        env={"FAKE_OCR_JSON": '{"comments": []}'})
d = (verdict_event() or {}).get("data") or {}
if not (d.get("reviewed_from") or d.get("reviewed_to") or d.get("reviewed_commit")):
    bad.append(f"#112 review_verdict records no range/head: {sorted(d)}")

# #106 A truncated value flag is a usage error (2), not "the second opinion
# refused the change" (1).
r = run(["--from"])
if r.returncode != 2:
    bad.append(f"#106 a truncated --from exited {r.returncode}, expected 2")

# #109 An ocr tool failure is a tooling error (2), not a policy refusal (1).
reset_trace()
r = run([], env={"FAKE_OCR_FAIL": "1"})
if r.returncode != 2:
    bad.append(f"#109 an ocr tool failure exited {r.returncode}, expected 2")

# #109 (the other half) A report that is not valid JSON is a tooling error.
# An uncaught json.loads exited 1, which the contract calls "the second
# opinion refused the change" -- a tool fault read as a policy decision.
reset_trace()
r = run([], env={"FAKE_OCR_JSON": "{not json"})
if r.returncode != 2:
    bad.append(f"#109 an unparseable report exited {r.returncode}, expected 2")

shutil.rmtree(td, ignore_errors=True)
print("ok" if not bad else "; ".join(bad))

PY
TPRB="$(python3 -I "$TPRB_PY")"
rm -f "$TPRB_PY"
if [ "$TPRB" = "ok" ]; then
  ok "third-party-review: unreadable report, stale report, unknown severity, double-count, range, exit codes"
else
  bad "third-party-review (batch 5b): $TPRB"
fi

# --- batch 5c · 交付证据写准 ------------------------------------------------
# 标题是必填的不能同时当证据；## 结论 查全文；/note 不是送达；--delegate 是
# 派工要发 handoff_enqueued；成员回来关掉上一单；轨迹写进 workspace 不是 cwd。
PC_PY="$(mktemp)"
cat > "$PC_PY" <<'PY'
import sys, json, os, subprocess, tempfile, shutil
from pathlib import Path

bad = []
ROOT = Path(".").resolve()
PC = ROOT / "bin" / "post-comment"
td = Path(tempfile.mkdtemp())
ws = td / "ws"
ws.mkdir()
repo = td / "repo"
repo.mkdir()

fakebin = td / "bin"
fakebin.mkdir()
(fakebin / "multica").write_text("""#!/usr/bin/env bash
if [ "$1" = "issue" ] && [ "$2" = "comment" ] && [ "$3" = "add" ]; then
  echo "comment-uuid-1"; exit 0
fi
if [ "$1" = "issue" ] && [ "$2" = "get" ]; then
  echo '{"identifier":"QUANT-901","key":"QUANT-901","id":"QUANT-901","title":"t"}'
  exit 0
fi
exit 0
""", encoding="utf-8")
(fakebin / "multica").chmod(0o755)

(fakebin / "ctx").write_text("""#!/usr/bin/env bash
STATE_FILE="$FAKE_CTX_STATE"
CMD="$1"; shift
case "$CMD" in
  get)
    STATE=""; [ -f "$STATE_FILE" ] && STATE="$(cat "$STATE_FILE")"
    printf '{"key":"QUANT-901","id":"QUANT-901","state":"%s"}\n' "${STATE:-}"
    exit 0 ;;
  state)
    while [ $# -gt 0 ]; do
      case "$1" in
        --state) printf '%s' "${2:-}" > "$STATE_FILE"; shift 2 ;;
        *) shift ;;
      esac
    done
    exit 0 ;;
  *) exit 0 ;;
esac
""", encoding="utf-8")
(fakebin / "ctx").chmod(0o755)

# No `mention` stub. post-comment calls `$HERE/mention`, not the one on PATH --
# one path means one gate -- so a PATH stub here was dead code that let the
# real bin/mention run and find no roster. Identity resolution is a fact about
# the cached roster, so this fixture supplies one.
ctxdir = td / "ctx"
ctxdir.mkdir()
(ctxdir / "roster.json").write_text(json.dumps({
    "fetched_at": 1,
    "agents": [
        {"name": "Dev",  "id": "11111111-1111-1111-1111-111111111111", "archived": False},
        {"name": "Test", "id": "22222222-2222-2222-2222-222222222222", "archived": False},
    ],
    "squads": [],
}, ensure_ascii=False), encoding="utf-8")

def run(args, body, agent="Dev"):
    bodyf = td / "body.md"
    bodyf.write_text(body, encoding="utf-8")
    e = dict(os.environ)
    e["PATH"] = f"{fakebin}:{e['PATH']}"
    e["QUANT_WORKSPACE"] = str(ws)
    e["QUANT_CONTEXT_DIR"] = str(ctxdir)
    e["FAKE_CTX_STATE"] = str(td / "ctx-state.json")
    return subprocess.run(
        ["bash", str(PC), "QUANT-901", "--content-file", str(bodyf),
         "--agent", agent] + args,
        capture_output=True, text=True, env=e, cwd=str(repo))

def trace_events():
    # Shared or per-issue: see the note on run() above. Pinned to one
    # filename, this reported "events=[]" as soon as the writer moved.
    out = []
    files = [ws / ".multica" / "task" / "execution_trace.jsonl"]
    per = ws / ".multica" / "task" / "execution_traces"
    if per.is_dir():
        files += sorted(per.glob("*.jsonl"))
    for f in files:
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out

def reset():
    (ws / ".multica" / "task" / "execution_trace.jsonl").unlink(missing_ok=True)
    per = ws / ".multica" / "task" / "execution_traces"
    if per.is_dir():
        for f in per.glob("*.jsonl"):
            f.unlink(missing_ok=True)
    (td / "ctx-state.json").unlink(missing_ok=True)

# #24 The mandatory `## 结论` heading is Chinese. Counting the whole body means
# a terminal comment whose reasoning is English always passes. The heading is
# required, so it cannot also be the evidence for "this is in Chinese".
reset()
r = run(["--terminal"], "## 结论\nLGTM\n\nLooks fine.\n")
if r.returncode == 0:
    bad.append("#24 a terminal comment whose only Chinese is the required heading passed: " + r.stderr.strip()[-90:])

reset()
r = run(["--terminal"], "## 结论\n代码改完了，测试通过。\n")
if r.returncode != 0:
    bad.append("#24 real Chinese reasoning was refused: " + r.stderr.strip()[-90:])

# #205 The non-terminal prohibition on `## 结论` is about the body, not line 1.
reset()
r = run([], "Dispatch to Dev.\n## 结论\nall done\n")
if r.returncode == 0:
    bad.append("#205 a non-terminal comment carried a heading on line 2: " + r.stderr.strip()[-90:])

# #25 A /note wakes nobody, so it is not a delivery. A delivery writeback for
# it fed G20's "the handoff reached the issue" check.
reset()
r = run(["--note"], "just a record, nobody mentioned here\n")
actions = [e.get("action") for e in trace_events()]
if "writeback" in actions:
    bad.append(f"#25 a --note emitted a delivery writeback: {actions} (rc={r.returncode} {r.stderr.strip()[-60:]})")

# #26 `--delegate` is a dispatch. G20/G23 read `handoff_enqueued`; the script
# only wrote ctx state and a log entry, so a real dispatch read as "no
# dispatch in this run" and G20 passed without inspecting anything.
reset()
r = run(["--delegate", "Dev"],
        "Go ahead, [@Dev](mention://agent/11111111-1111-1111-1111-111111111111)\n")
actions = [e.get("action") for e in trace_events()]
if "handoff_enqueued" not in actions:
    bad.append(f"#26 --delegate emitted no handoff_enqueued: {actions}")

# #27 The delegate's state is set in_progress and nothing in the sanctioned
# path clears it, so every later dispatch to that agent is refused. The member
# showing up again is what closes the previous one.
reset()
run(["--delegate", "Dev"],
    "Go ahead, [@Dev](mention://agent/11111111-1111-1111-1111-111111111111)\n")
run([], "Done, moving on.\n", agent="Dev")     # the delegate reports back
r = run(["--delegate", "Dev"],
        "Another one, [@Dev](mention://agent/11111111-1111-1111-1111-111111111111)\n")
if r.returncode != 0:
    bad.append("#27 a second delegation was refused by a state nothing clears: "
               + r.stderr.strip()[-90:])

shutil.rmtree(td, ignore_errors=True)
print("ok" if not bad else "; ".join(bad))

PY
PCB="$(python3 -I "$PC_PY")"
rm -f "$PC_PY"
if [ "$PCB" = "ok" ]; then
  ok "post-comment: heading-as-evidence, note-is-not-delivery, delegate-is-a-handoff, state clears, workspace"
else
  bad "post-comment evidence (batch 5c): $PCB"
fi

# --- batch 7 · 药方要能抄 ------------------------------------------------------
# 提示就是给 agent 抄的。少一个必填 flag、尖括号带空格，抄了就炸。
RX_PY="$(mktemp)"
cat > "$RX_PY" <<'PY'

import sys, re, subprocess, tempfile, shutil
sys.path.insert(0, ".")
from pathlib import Path

bad = []
td = Path(tempfile.mkdtemp())

# A remedy that cannot be copied is not a remedy. These three used to carry
# commands that failed on the first flag -- a required one missing, or a bare
# <placeholder with spaces> that bash reads as a redirection. Copy each one
# and run it: the failure must not be a usage error.

def hint_of(gate_mod, events):
    import importlib
    m = importlib.import_module(f"gates.{gate_mod}")
    r = m.check(events, [])
    return r.hint or ""

# G18 -- prod-approve grant needs --expires-at; the hint omitted it.
import importlib
g18 = importlib.import_module("gates.g18_prod_op_approval")
h = hint_of("g18_prod_op_approval", [
    {"action": "prod_op_executed", "actor": "dev", "phase": "P7", "seq": 1,
     "data": {"operation": "backfill", "by": "dev"}},
])
for flag in ("--operation", "--by", "--reason", "--ticket", "--expires-at"):
    if flag not in h:
        bad.append(f"G18 hint omits {flag}")
else:
    # copy it: fill the placeholders and run. A usage error is the failure
    # this fixture is for.
    cmd = re.search(r"`(bin/prod-approve grant[^`]*)`", h)
    if not cmd:
        bad.append("G18 hint carries no runnable prod-approve grant")
    else:
        filled = (cmd.group(1)
                  .replace("<issue>", "K")
                  .replace("<op>", "backfill")
                  .replace("<you>", "human")
                  .replace("…", "because")
                  .replace("<ref>", "T-1")
                  .replace("YYYY-MM-DD", "2099-12-31"))
        r = subprocess.run(["bash", "-c", f"cd {td} && QUANT_WORKSPACE={td} "
                            f"bash {Path('bin/prod-approve').resolve()} "
                            + filled.split("prod-approve", 1)[1]],
                           capture_output=True, text=True)
        if r.returncode == 2 and "unrecognized" in (r.stderr + r.stdout):
            bad.append("G18's remedy is not copyable: " + (r.stderr or r.stdout).strip()[:110])

# G24 -- `--actor <the seat that closed: finalize or human>` is a redirection.
g24 = importlib.import_module("gates.g24_finalize_monopoly")
h24 = hint_of("g24_finalize_monopoly", [
    {"action": "pr_merged", "actor": "finalize", "phase": "P7", "seq": 1,
     "data": {"url": "https://x/pull/1", "merge_commit_sha": "abc"}},
])
if re.search(r"<[^>]* [^>]*>", h24):
    bad.append("G24 hint has a bare <placeholder with spaces> bash will read as a redirect")
if "tools/trace_writer.py" not in h24:
    bad.append("G24 hint lost the writeback command")

# G28 -- bin/mc issue-create requires --title; the hint omitted it.
g28 = importlib.import_module("gates.g28_roadmap_advanced")
h28 = getattr(g28, "GATE_STOPS", "")
# pull the hint off a failing check
r = g28.check([
    {"action": "writeback", "actor": "orchestrator", "phase": "P7", "seq": 1,
     "data": {"field": "stage", "value": "1", "target": "K", "issue_id": "K"}},
], [])
h28 = r.hint or ""
if "issue-create" in h28 and "--title" not in h28:
    bad.append("G28 hint omits --title, which issue-create requires")

shutil.rmtree(td, ignore_errors=True)
print("ok" if not bad else "; ".join(bad))

PY
RX="$(python3 -I "$RX_PY")"
rm -f "$RX_PY"
if [ "$RX" = "ok" ]; then
  ok "gate remedies are copyable: G18 flags, G24 placeholders, G28 --title"
else
  bad "gate remedies (batch 7): $RX"
fi

# --- G11/G12 判的是本角色自己的声明，不是共享前缀 ---------------------
# 前缀曾把每道门列给每个人，判拼装 prompt 就人人已接线。对象是 seat 自己的
# gates: 声明；G11 管「提到没有」，G12 管「有没有可抄可跑的调用」。
GW_PY="$(mktemp)"
cat > "$GW_PY" <<'PY'

import sys, tempfile, shutil
sys.path.insert(0, ".")
from pathlib import Path
from gates import g11_no_orphan_gates as g11
from gates import g12_gates_wired as g12
from gates._lib import owner_gate_claim

bad = []
td = Path(tempfile.mkdtemp())

# The shared prefix runs the whole gate set for everybody. Grading the *assembled*
# prompt made every owner read as wired for every gate it owns -- the false
# green this whole pair of gates exists to refuse. The object is the seat's
# own claim now.
role = td / "agents" / "dev"
role.mkdir(parents=True)
(role / "agent.yaml").write_text("name: dev\n", encoding="utf-8")
(role / "instructions.md").write_text("Just do the work.\n", encoding="utf-8")

claim = owner_gate_claim(role)
if g11._cited(claim, "G1", "gates.g01_task_type"):
    bad.append("a brief that names nothing counts as citing G1")
if g11._cited("the shared prefix says run G10 and G11", "G1", "gates.g01_task_type"):
    bad.append("G1 is cited by the text G10 — a whole-token match must not see it")

# The judge object is the seat's own prompt layers, not a claim in
# agent.yaml. A `gates:` key there is documentation; wiring lives in the
# text the seat actually ships.
(role / "agent.yaml").write_text("name: dev\ngates: [G1, G2, G3]\n", encoding="utf-8")
claim = owner_gate_claim(role)
if g11._cited(claim, "G1", "gates.g01_task_type"):
    bad.append("a gates: key in agent.yaml counts as wiring")

# G12: naming a gate in prose is not invoking it. That division is the point —
# G11 owns "is it mentioned", G12 owns "is there a command you can copy".
if g12._invoked("I run G1 and check G2", "G1", "gates.g01_task_type"):
    bad.append("G12 counted prose as an invocation")
if not g12._invoked("run `python3 gates/g01_task_type.py --workspace .`", "G1",
                    "gates.g01_task_type"):
    bad.append("G12 did not count a real command as an invocation")

shutil.rmtree(td, ignore_errors=True)
print("ok" if not bad else "; ".join(bad))

PY
GW="$(python3 -I "$GW_PY")"
rm -f "$GW_PY"
if [ "$GW" = "ok" ]; then
  ok "G11/G12 grade the seat's own claim, not the shared prefix"
else
  bad "G11/G12 wiring (structural): $GW"
fi

# --- 反向断言：core 齐全也不得替 owner 背书 --------------------------------
# core 前缀末尾的 bash 块把整套门列成可抄命令，装配进每个 agent。判
# assembled 就人人已接线。语料是 owner 自有层；self_test 走纯函数绕过了装配。
GA_PY="$(mktemp)"
cat > "$GA_PY" <<'PY'

import sys, tempfile, shutil
sys.path.insert(0, ".")
from pathlib import Path
from gates import g11_no_orphan_gates as g11
from gates import g12_gates_wired as g12
from gates._lib import (assemble_prompt, assemble_prompt_owner_layers,
                        gate_mentioned)

bad = []
td = Path(tempfile.mkdtemp())

# The regression this whole group is about: `prompts/_prefix.core.md` ends
# with a bash block running every gate as a copyable `python3 gates/gNN_*.py`
# lines, and `assemble_prompt` puts that file in front of every agent. G11's
# `_cited` and G12's `_invoked` graded that assembled text and answered yes
# for every owner, for every gate -- both permanently green while nobody
# wired anything. The self-tests could not see it because they feed the pure
# matchers and never walk the assembly path.
role = td / "agents" / "dev"
role.mkdir(parents=True)
(role / "agent.yaml").write_text(
    "name: dev\nmultica:\n  AGENT_PREFIX_TIERS: [core]\n", encoding="utf-8")
(role / "instructions.md").write_text("Just do the work.\n", encoding="utf-8")

assembled = assemble_prompt(role)
owners = assemble_prompt_owner_layers(role)

# core's runbook is a glob over gates/*.py: it says "run them all" and names
# no individual gate. That is deliberate -- a per-gate list in a file every
# agent gets is what made every owner read as wired for every gate.
if "gates/g*.py" not in assembled:
    bad.append("core's close-out runbook is gone from the assembled prompt")
if gate_mentioned(owners, "G9", "gates.g09_plan_vs_diff"):
    bad.append("a brief that says nothing counts as citing G9")

# The reverse assertion: this seat's own layer deliberately omits G9. G11
# and G12 must FAIL, even though core's runbook is right there.
if g11._cited(owners, "G9", "gates.g09_plan_vs_diff"):
    bad.append("G11 counted the shared runbook as the seat's citation of G9")
if g12._invoked(owners, "G9", "gates.g09_plan_vs_diff"):
    bad.append("G12 counted the shared runbook as the seat's invocation of G9")

# And when the seat does carry its own command line naming G9, both pass.
(role / "instructions.md").write_text(
    "Do the work.\n\n`for p in gates/g*.py; do python3 $p.py --workspace .;"
    " done  # mine: G9 G12`\n", encoding="utf-8")
owners = assemble_prompt_owner_layers(role)
if not g11._cited(owners, "G9", "gates.g09_plan_vs_diff"):
    bad.append("G11 did not count the seat's own command line as citing G9")
if not g12._invoked(owners, "G9", "gates.g09_plan_vs_diff"):
    bad.append("G12 did not count the seat's own command line as invoking G9")
if g12._invoked(owners, "G3", "gates.g03_metadata_writeback"):
    bad.append("G12 counted a command naming G9 as invoking G3")

# #203 / #48: one shape set. `G1` must not be cited by `G12`; a path mention
# must count as a mention even with no command.
if gate_mentioned("see G12 for details", "G1", "gates.g01_task_type"):
    bad.append("G1 is cited by the text G12")
if not gate_mentioned("gates/g09_plan_vs_diff without a command", "G9",
                      "gates.g09_plan_vs_diff"):
    bad.append("a path mention is not recognised as a mention")
if g12._invoked("we push the diff in `code` and name G9", "G9",
                "gates.g09_plan_vs_diff"):
    bad.append("G12 counted prose with a stray backtick as a command")
if g12._invoked("run python3 gates/g09_plan_vs_diff.py --workspace .", "G9",
                "gates.g09_plan_vs_diff"):
    pass
else:
    bad.append("G12 did not count a real command as an invocation")

shutil.rmtree(td, ignore_errors=True)
print("ok" if not bad else "; ".join(bad))

PY
GA="$(python3 -I "$GA_PY")"
rm -f "$GA_PY"
if [ "$GA" = "ok" ]; then
  ok "G11/G12 ignore the shared core list; owner layers are the corpus"
else
  bad "G11/G12 corpus (root A): $GA"
fi

# End to end: a close-out that claims no code delivery while a merge landed is
# a wash-trade, and it bounces to the orchestrator — not to whoever happens to
# be next in the list.
BT="$(mktemp -d)"
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase P0 --actor orchestrator \
  --action task_started --data '{"issue_key":"K","agent":"orchestrator","role":"orchestrator"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase P0 --actor orchestrator \
  --action writeback --data '{"field":"contract_terminal_intent","value":"cancelled","target":"K","issue_id":"K"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase P2 --actor dev \
  --action code_changed --data '{"issue_key":"K","files":["a.py"],"diff_stat":"x"}' >/dev/null 2>&1
python3 -I tools/trace_writer.py emit --workspace "$BT" --phase P6 --actor dev \
  --action pr_merged --data '{"issue_key":"K","url":"https://github.com/o/r/pull/9","merge_commit_sha":"deadbeef"}' >/dev/null 2>&1
FJSON="$(python3 -I gates/finalize.py --workspace "$BT" --no-gh --json 2>/dev/null || true)"
if printf '%s' "$FJSON" | grep -q '"first_fail": *"H7"' && printf '%s' "$FJSON" | grep -q '"bounce_to": *"orchestrator"'; then
  ok "a wash-trade bounces to the orchestrator as first_fail"
else
  bad "wash-trade routing wrong: $(printf '%s' "$FJSON" | tr -d '\n' | head -c 220)"
fi
rm -rf "$BT"

# The second opinion. There is no second-review agent: ocr is already a
# process with its own context, which is the independence that matters. G19
# checks the review happened and was graded by its own severity rule; H2
# checks both sources approved.
TPR="$(python3 -I - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, ".")
from gates import finalize as fin
from gates import g19_thirdparty_review as g19

bad = []

def ev(action, actor, seq, **data):
    return {"action": action, "actor": actor, "phase": "P5", "seq": seq, "data": data}

first = ev("review_verdict", "review", 1, verdict="approved",
           reviewer="review", findings_count=0, must_fix_count=0)
clean = ev("review_verdict", "ocr", 2, verdict="approved", reviewer="ocr",
           findings_count=0, must_fix_count=0,
           severity_counts={}, category_counts={})

# severity -> verdict is one table, not a per-call judgement
if g19.verdict_for({"high": 1}, {}) != "needs_changes":
    bad.append("a high finding did not map to needs_changes")
if g19.verdict_for({"medium": 1}, {}) != "approved_with_caveats":
    bad.append("a medium finding did not map to caveats")
if g19.verdict_for({"low": 3}, {}) != "approved":
    bad.append("low findings did not map to approved")
if g19.verdict_for({"low": 1}, {"security": 1}) != "needs_changes":
    bad.append("a security finding did not block at low severity")

# the second opinion must be from somewhere else
if g19.check([first]).passed:
    bad.append("G19 passed a first review with no second opinion")
if not g19.check([first, clean]).passed:
    bad.append("G19 refused two independent reviews")
if g19.check([first, dict(clean, actor="review",
                          data=dict(clean["data"], reviewer="review"))]).passed:
    bad.append("G19 passed one opinion counted twice")

# and it must not contradict the counts it arrived with
waved = ev("review_verdict", "ocr", 2, verdict="approved", reviewer="ocr",
           findings_count=1, must_fix_count=1,
           severity_counts={"high": 1}, category_counts={})
if g19.check([first, waved]).passed:
    bad.append("G19 passed a waved-through high finding")

# H2 eats both verdicts
if fin.check_review_verdict([first])["passed"]:
    bad.append("H2 accepted a single-source approval")
if not fin.check_review_verdict([first, clean])["passed"]:
    bad.append("H2 refused two independent approvals")

# Latest verdict per reviewer. A superseded `needs_changes` is history, not a
# standing block; the reverse order still fails, because the later grade is
# the standing one.
stale_then_ok = [first,
                 ev("review_verdict", "review", 2, verdict="needs_changes",
                    reviewer="review", findings_count=1, must_fix_count=1),
                 ev("review_verdict", "review", 3, verdict="approved",
                    reviewer="review", findings_count=0, must_fix_count=0),
                 clean]
if not fin.check_review_verdict(stale_then_ok)["passed"]:
    bad.append("H2 blocked on a superseded needs_changes")
ok_then_bad = [first,
               ev("review_verdict", "review", 2, verdict="approved",
                  reviewer="review", findings_count=0, must_fix_count=0),
               ev("review_verdict", "review", 3, verdict="needs_changes",
                  reviewer="review", findings_count=1, must_fix_count=1),
               clean]
if fin.check_review_verdict(ok_then_bad)["passed"]:
    bad.append("H2 passed on an approved verdict that a later needs_changes overturned")

# a defect goes to the code; a missing grade goes back for re-grading
r = fin.check_review_verdict([ev("review_verdict", "ocr", 1, verdict="needs_changes",
                                 reviewer="ocr", findings_count=2, must_fix_count=2,
                                 severity_counts={"high": 2}, category_counts={})])
if (r.get("detail") or {}).get("bounce_to") != "dev":
    bad.append(f"needs_changes with must-fix did not route to dev: {r}")
r = fin.check_review_verdict([ev("review_verdict", "review", 1, verdict="needs_changes",
                                 reviewer="review", findings_count=1, must_fix_count=0)])
if (r.get("detail") or {}).get("bounce_to") != "review":
    bad.append(f"a grade without must-fix did not route to review: {r}")

print("ok" if not bad else "; ".join(bad))
PY
)"
if [ "$TPR" = "ok" ]; then
  ok "G19 severity mapping, independence, and H2's two-source rule"
else
  bad "second-opinion checks: $TPR"
fi

# End to end with a stub `ocr`, so the whole path is exercised without an LLM
# and without a network. The mapping is the gate's, not a second copy here.
BT="$(mktemp -d)"
mkdir -p "$BT/.multica/task" "$BT/stub"
cat > "$BT/stub/ocr" <<'STUB'
#!/usr/bin/env bash
out=""
while [ $# -gt 0 ]; do case "$1" in --output) out="$2"; shift 2 ;; *) shift ;; esac; done
cat > "$out" <<'JSON'
{"comments":[{"path":"a.py","content":"off by one","start_line":1,"end_line":1,"category":"bug","severity":"high"}]}
JSON
STUB
chmod +x "$BT/stub/ocr"
# Exit codes: 0 recorded and approved, 1 recorded and needs_changes, 2 the
# run itself broke. A refused change is a result, not a tooling failure.
set +e
PATH="$BT/stub:$PATH" bash bin/third-party-review --issue K --workspace "$BT" \
  --from main --to feat >/dev/null 2>&1
TPR_RC=$?
set -e
case "$TPR_RC" in
  0|1) ok "third-party-review records a second opinion (rc=$TPR_RC)" ;;
  *)   bad "third-party-review failed against a working ocr (rc=$TPR_RC)" ;;
esac
# shellcheck disable=SC2046  # `traces` lists files; splitting is the point
V="$(cat $(traces "$BT") 2>/dev/null || true)"
if printf '%s' "$V" | grep -q 'needs_changes'; then
  ok "a high finding becomes needs_changes"
else
  bad "a high finding did not become needs_changes"
fi
if python3 -I gates/g19_thirdparty_review.py --workspace "$BT" >/dev/null 2>&1; then
  ok "G19 accepts an honestly-graded second opinion"
else
  bad "G19 rejected a correctly-graded second opinion"
fi

# and the dry run must not spend a review
if bash bin/third-party-review --issue K --workspace "$BT" --from main --to feat \
     --dry-run >/dev/null 2>&1; then
  ok "third-party-review dry-run spends nothing"
else
  bad "third-party-review --dry-run failed"
fi
rm -rf "$BT"

# verdict.py / finalize.py against fixture traces. The agent never grades
# itself: fixture C is an agent that changed code and stopped without
# running a test, and the verdict must be reject with the missing action
# named.
GT="$(mktemp -d)"
gtemit() { python3 -I tools/trace_writer.py emit --workspace "$GT" --phase "$1" --actor "$2" --action "$3" --data "$4" >/dev/null 2>&1; }

# A — writeback only: analysis, and a pass is available.
rm -rf "$GT"; mkdir -p "$GT"
gtemit P0 dev    task_started  '{"issue_key":"K","agent":"dev","role":"dev"}'
gtemit P0 dev    context_read  '{"issue_key":"K"}'
gtemit P7 dev    writeback     '{"field":"decision","value":"x","target":"K","issue_id":"K"}'
V="$(python3 -I gates/verdict.py --workspace "$GT" --json 2>/dev/null || true)"
if printf '%s' "$V" | grep -q '"task_type": *"analysis"' && printf '%s' "$V" | grep -q '"verdict": *"pass"'; then
  ok "verdict: writeback-only run is a passing analysis"
else
  bad "verdict: expected analysis/pass, got: $(printf '%s' "$V" | tr -d '\n' | head -c 200)"
fi

# C — code changed, nothing delivered: reject, and the missing action is named.
rm -rf "$GT"; mkdir -p "$GT"
gtemit P0 dev    task_started  '{"issue_key":"K","agent":"dev","role":"dev"}'
gtemit P1 dev    plan_drafted  '{"issue_key":"K","path":"task/plan.md","sections":3,"ac_count":2}'
gtemit P2 dev    code_changed  '{"issue_key":"K","files":["a.py"],"diff_stat":"a.py | 2 +"}'
V="$(python3 -I gates/verdict.py --workspace "$GT" --json 2>/dev/null || true)"
if printf '%s' "$V" | grep -q '"verdict": *"reject"' \
   && printf '%s' "$V" | grep -q '"task_type": *"development"' \
   && printf '%s' "$V" | grep -q 'test_run'; then
  ok "verdict: an undelivered development run is a reject naming test_run"
else
  bad "verdict: expected reject/development with test_run missing, got: $(printf '%s' "$V" | tr -d '\n' | head -c 200)"
fi

# A self-awarded pass must not rescue it: the same events with a claim in the
# data still reject, because the claim is not an event the gates consume.
rm -rf "$GT"; mkdir -p "$GT"
gtemit P0 dev    task_started  '{"issue_key":"K","agent":"dev","role":"dev","verdict":"pass"}'
gtemit P1 dev    plan_drafted  '{"issue_key":"K","path":"task/plan.md","sections":3,"ac_count":2,"verdict":"pass"}'
gtemit P2 dev    code_changed  '{"issue_key":"K","files":["a.py"],"diff_stat":"a.py | 2 +","verdict":"pass"}'
V="$(python3 -I gates/verdict.py --workspace "$GT" --json 2>/dev/null || true)"
if printf '%s' "$V" | grep -q '"verdict": *"reject"'; then
  ok "verdict: a self-awarded pass in the data is ignored"
else
  bad "verdict: a self-awarded pass changed the outcome: $(printf '%s' "$V" | tr -d '\n' | head -c 200)"
fi

# A direct dispatch has no plan on record, and that is the legacy_reconcile
# shape, not a gap -- rules say it "still has to close". Demanding plan_drafted
# here is demanding evidence the work never promised.
rm -rf "$GT"; mkdir -p "$GT"
gtemit P0 dev    task_started  '{"issue_key":"K","agent":"dev","role":"dev"}'
gtemit P2 dev    code_changed  '{"issue_key":"K","files":["a.py"],"diff_stat":"a.py | 2 +"}'
gtemit P3 dev    test_run      '{"issue_key":"K","cmd":"pytest","exit_code":0,"log_path":"task/t.log","test_count":1,"failed_count":0}'
gtemit P4 dev    pr_created    '{"issue_key":"K","url":"https://github.com/o/r/pull/1","target_branch":"develop","source_branch":"a","sha":"abc"}'
V="$(python3 -I gates/verdict.py --workspace "$GT" --json 2>/dev/null || true)"
# Scope the assertion to missing_actions: other gates may still mention
# plan_drafted in their own evidence without it being a missing-action verdict.
if printf '%s' "$V" | grep -q '"missing_actions": *\[\]'; then
  ok "verdict: a direct dispatch with no plan is not held to plan_drafted"
else
  bad "verdict: a direct dispatch is still held to plan_drafted: $(printf '%s' "$V" | tr -d '\n' | head -c 200)"
fi

# finalize.py: the objective checks. A PR aimed at main, an open block
# and too many rounds must each fail their own H, and --no-gh must not turn
# a real failure into a pass. H2 wants two independent approvals, so the
# fixture carries the review agent's grade and ocr's.
rm -rf "$GT"; mkdir -p "$GT"
gtemit P0 dev    task_started      '{"issue_key":"K","agent":"dev","role":"dev"}'
gtemit P1 dev    plan_drafted      '{"issue_key":"K","path":"task/plan.md","sections":3,"ac_count":1}'
gtemit P2 dev    code_changed      '{"issue_key":"K","files":["a.py"],"diff_stat":"a.py | 2 +"}'
gtemit P3 dev    test_run          '{"issue_key":"K","cmd":"pytest","exit_code":0,"log_path":"task/t.log","test_count":1,"failed_count":0}'
gtemit P4 dev    pr_created        '{"issue_key":"K","url":"https://github.com/o/r/pull/9","target_branch":"main","source_branch":"feat","sha":"abc"}'
gtemit P5 dev    review_verdict    '{"issue_key":"K","verdict":"approved","reviewer":"review","findings_count":0,"must_fix_count":0}'
gtemit P5 ocr    review_verdict    '{"issue_key":"K","verdict":"approved","reviewer":"ocr","findings_count":0,"must_fix_count":0,"severity_counts":{},"category_counts":{}}'
gtemit P6 dev    writeback         '{"field":"pr_url","value":"https://github.com/o/r/pull/9","target":"K","issue_id":"K"}'
gtemit M-1 dev   blocked_set       '{"issue_key":"K","reason_code":"env_missing","evidence":"Traceback: permission denied on the runner"}'
gtemit P6 dev    iteration_completed '{"issue_key":"K","round":1,"verdict":"fail"}'
gtemit P6 dev    iteration_completed '{"issue_key":"K","round":2,"verdict":"fail"}'
gtemit P6 dev    iteration_completed '{"issue_key":"K","round":3,"verdict":"fail"}'
gtemit P6 dev    iteration_completed '{"issue_key":"K","round":4,"verdict":"fail"}'
gtemit P6 dev    iteration_completed '{"issue_key":"K","round":5,"verdict":"fail"}'
F="$(python3 -I gates/finalize.py --workspace "$GT" --no-gh 2>&1 || true)"
for want in "FAIL H1" "ok   H2" "ok   H3" "FAIL H4" "FAIL H5"; do
  if printf '%s' "$F" | grep -qF "$want"; then
    ok "finalize reports '$want'"
  else
    bad "finalize did not report '$want'; got: $(printf '%s' "$F" | tr '\n' ';' | head -c 220)"
  fi
done
if python3 -I gates/finalize.py --workspace "$GT" --no-gh >/dev/null 2>&1; then
  bad "finalize passed a run with an open block and 5 rounds"
else
  ok "finalize exits non-zero on objective failures"
fi

# G15 wraps finalize; it must reach the same conclusion.
if python3 -I gates/g15_finalize_hard.py --workspace "$GT" >/dev/null 2>&1; then
  bad "G15 passed a run finalize refuses"
else
  ok "G15 agrees with finalize"
fi

rm -rf "$GT"

# ── 16. Orchestration reconcile ──────────────────────────────────────
# The stateless scan-decide-act CLI the orchestrator runs after every wake.
# Two properties matter enough to assert here:
#
#   (a) the pure functions decide correctly — the dependency topology, the
#       idempotency latch and the dispatch mention are where an orchestration
#       quietly goes wrong, so each ships fixtures;
#   (b) a query failure is an error, never "nothing to do". The single most
#       expensive bug this replaces is a reconcile that silently return 0 on
#       a failed lookup and looked like it had run.
echo "orchestration reconcile"
OR=bin/orch-reconcile

if python3 -I bin/orch_reconcile.py --self-test >/tmp/quant-orch-selftest.$$ 2>&1; then
  ok "orch-reconcile pure-function fixtures ($(grep -c '^ok' /tmp/quant-orch-selftest.$$))"
else
  bad "orch-reconcile self-test failed"
  while read -r line; do note "$line"; done < /tmp/quant-orch-selftest.$$
fi
rm -f /tmp/quant-orch-selftest.$$

# A missing command is a refusal (2), not a silent no-op (0).
if "$OR" >/dev/null 2>&1; then
  bad "orch-reconcile ran with no command"
else
  RC=0; "$OR" >/dev/null 2>&1 || RC=$?
  [ "$RC" -eq 2 ] && ok "no command is refused with exit 2" \
                  || bad "no command exited $RC, expected 2"
fi

# A missing required argument is a failure (1).
RC=0; "$OR" compute-next-iteration >/dev/null 2>&1 || RC=$?
if [ "$RC" -eq 1 ]; then
  ok "missing --issue is exit 1 with a reason"
else
  bad "missing --issue exited $RC, expected 1"
fi

# With no multica on PATH the reconcile must fail loudly. Returning 0 would
# mean every downstream gate believes the merge was reconciled.
NOCLI_OUT="$(env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$HOME" \
  "$OR" reconcile-mr-merged --dry-run 2>&1 || true)"
NOCLI_RC=0
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$HOME" \
  "$OR" reconcile-mr-merged --dry-run >/dev/null 2>&1 || NOCLI_RC=$?
if [ "$NOCLI_RC" -ne 0 ] && printf '%s' "$NOCLI_OUT" | grep -qi 'multica'; then
  ok "a query failure is an error that names the cause"
else
  bad "reconcile with no multica exited $NOCLI_RC and said: $NOCLI_OUT"
fi

# --self-test must not require a subcommand, and the trampoline must reach it.
if "$OR" --self-test >/dev/null 2>&1; then
  ok "trampoline reaches --self-test"
else
  bad "bin/orch-reconcile --self-test failed through the trampoline"
fi

# G28's producer and G28's consumer must agree on one shape. A feed that
# writes something the gate cannot judge is worse than no feed: it looks
# wired and is dead. QUANT-3 was this failure live — stages 1-3 complete,
# the roadmap defined 13, nothing opened stage 4, every check green.
RM_PY="/tmp/quant-roadmap-shape.$$.py"
cat > "$RM_PY" <<'PY'
import importlib, json, sys
sys.path.insert(0, ".")
sys.path.insert(0, "bin")
orch = importlib.import_module("orch_reconcile")
g28 = importlib.import_module("gates.g28_roadmap_advanced")

def kids(stage, *statuses):
    return {"stage": stage, "total": len(statuses), "done": 0,
            "issues": [{"identifier": f"K-{stage}-{i}", "status": s}
                       for i, s in enumerate(statuses)]}

# 1. The producer's snapshot must round-trip through the gate's own decoder.
children = {"stages": [kids(1, "done", "done"), kids(2, "done"),
                       kids(3, "done", "done", "done")],
            "total": 6, "unstaged": []}
snap, skip = orch.roadmap_snapshot(children, 13)
assert skip is None, skip
assert snap == {"stages": {1: ["done", "done"], 2: ["done"],
                           3: ["done", "done", "done"]},
                "known_stages": 13}, snap
assert g28.parse_snapshot(json.dumps(snap)) is not None, "gate cannot decode it"

# 2. QUANT-3's shape must be a gap, not a rest state.
gaps = g28.stage_gaps(snap["stages"], snap["known_stages"])
assert gaps, "a finished stage with no successor was not a gap"

# 3. The extent is not guessable. max(observed) would call stage 3 the end.
snap, skip = orch.roadmap_snapshot(children, None)
assert snap is None and skip, "an unknown extent was invented"

# 4. One shape, not two. The hand-written form the tracker used to carry
#    (identifiers in a flat map, key `known`) is not what the gate reads —
#    which is the point: there is one producer shape and one consumer shape.
legacy = {"1": [["QUANT-4", "done"]], "known": 13}
assert g28.parse_snapshot(json.dumps(legacy)) is None, "legacy shape leaked in"

# 5. The last stage completing is a legitimate end.
snap, _ = orch.roadmap_snapshot(children, 3)
assert g28.stage_gaps(snap["stages"], snap["known_stages"]) == []
print("shape-ok")
PY
if RM_OUT="$(python3 -I "$RM_PY" 2>&1)" && printf '%s' "$RM_OUT" | grep -q 'shape-ok'; then
  ok "roadmap-scan's snapshot is the shape G28 judges (QUANT-3 stops, extent not guessed)"
else
  bad "roadmap snapshot shape disagreed with G28: $RM_OUT"
fi
rm -f "$RM_PY"

# A snapshot written with no recorded extent is not written at all. Guessing
# max(observed stages) is how a roadmap that stopped early looks finished.
EXT_PY="/tmp/quant-roadmap-extent.$$.py"
cat > "$EXT_PY" <<'PY'
import importlib, sys
sys.path.insert(0, ".")
sys.path.insert(0, "bin")
orch = importlib.import_module("orch_reconcile")
assert orch._extent_for({}, None) is None
assert orch._extent_for({"metadata": {"roadmap_stages": "13"}}, None) == 13
assert orch._extent_for({"metadata": {"roadmap_stages": "zzz"}}, None) is None
assert orch._extent_for({}, 7) == 7
print("extent-ok")
PY
if EXT_OUT="$(python3 -I "$EXT_PY" 2>&1)" && printf '%s' "$EXT_OUT" | grep -q 'extent-ok'; then
  ok "roadmap_stages is read, never inferred"
else
  bad "roadmap_stages resolution guessed an extent: $EXT_OUT"
fi
rm -f "$EXT_PY"

# Twin-capsule guard. g03 and finalize H3 asked "was this PR's URL written
# back?" in two places with two answers — g03 also accepted `comment` (which
# holds a comment id, never a URL) — and the substring form of both let
# /pr/10 vouch for /pr/1. One predicate in `_lib` now; this asserts the two
# call sites still agree, so fixing one cannot silently leave the other.
TWIN_PY="/tmp/quant-twin-capsule.$$.py"
cat > "$TWIN_PY" <<'PY'
import importlib, sys
sys.path.insert(0, ".")
g03 = importlib.import_module("gates.g03_metadata_writeback")
fx  = importlib.import_module("gates.finalize")

def ev(action, actor, seq, **data):
    return {"action": action, "actor": actor, "phase": "P7", "seq": seq, "data": data}

cases = {
    "exact":     ([ev("pr_created", "dev", 1, url="https://x/pr/1")],
                  [ev("writeback", "dev", 2, field="pr_url", value="https://x/pr/1")]),
    "collision": ([ev("pr_created", "dev", 1, url="https://x/pr/1")],
                  [ev("writeback", "dev", 2, field="pr_url", value="https://x/pr/10")]),
    "none":      ([ev("pr_created", "dev", 1, url="https://x/pr/1")], []),
}
for label, (prs, writes) in cases.items():
    a = g03.pr_url_written_back(prs, writes)
    b = fx._lib.pr_url_written_back(prs, writes)
    assert a == b, f"{label}: g03={a} H3={b} — the twins drifted"
print("twin-ok")
PY
if TWIN_OUT="$(python3 -I "$TWIN_PY" 2>&1)" && printf '%s' "$TWIN_OUT" | grep -q 'twin-ok'; then
  ok "g03 and finalize H3 answer the PR-url question identically"
else
  bad "g03 and H3 disagreed: $TWIN_OUT"
fi
rm -f "$TWIN_PY"

# One predicate for whitelist expiry. g11's orphan allowances and g22's
# planned hand-offs share `_lib.live_allowance`, so a malformed `expires_at`
# can no longer be admitted by one and refused by the other.
LIVE_PY="/tmp/quant-live-allowance.$$.py"
cat > "$LIVE_PY" <<'PY'
import datetime, importlib, sys
sys.path.insert(0, ".")
lib = importlib.import_module("gates._lib")
today = datetime.date(2026, 10, 20)
for raw, want_live in [("2026-10-21", True), ("2020-01-01", False),
                       ("", False), (None, False), ("9999-99-99", False),
                       ("zzz", False)]:
    live, problems = lib.live_allowance([{"target": "ghost", "expires_at": raw}], today)
    assert bool(live) is want_live, f"{raw!r}: live={bool(live)}"
    if not want_live:
        assert problems, f"{raw!r}: refused but not reported"
print("live-ok")
PY
if LIVE_OUT="$(python3 -I "$LIVE_PY" 2>&1)" && printf '%s' "$LIVE_OUT" | grep -q 'live-ok'; then
  ok "whitelist expiry is one rule: malformed or missing is a finding, never immortal"
else
  bad "whitelist expiry handling drifted: $LIVE_OUT"
fi
rm -f "$LIVE_PY"

# ── bypass semantics: one rule, three consumers ────────────────────────────
# A human override is a second fact about what to DO, never a rewrite of what
# the gate DECIDED. `passed` stays the gate's verdict; `effective` is the
# runner's signal. Three places answered "did this gate pass?" and, with a
# bypass in force, gave three answers: run_cli said effective=pass, finalize
# let the close-out through, and G15/verdict still failed and vetoed.
BYP_PY="/tmp/quant-bypass-semantics.$$.py"
cat > "$BYP_PY" <<'PY'
import datetime, importlib, sys
sys.path.insert(0, ".")
lib = importlib.import_module("gates._lib")
g15 = importlib.import_module("gates.g15_finalize_hard")
vd  = importlib.import_module("gates.verdict")
fx  = importlib.import_module("gates.finalize")

NOW = "2026-10-20T00:00:00Z"

def ev(action, actor, seq, **data):
    return {"action": action, "actor": actor, "phase": "P7", "seq": seq, "data": data}

def bypass(gate="H1", expires_at="2099-01-01"):
    return ev("gate_bypass_set", "human", 1, gate=gate, expires_at=expires_at,
              reason="human decided", evidence="signed off")

# A development run with an unmerged PR: H1 fails, and the only thing that
# keeps it open is a handoff.
# H1 checks the URL against PR_URL_RE; a shapeless stub like https://x/pr/1
# fails on the URL and never reaches the rule under test. Every other hard
# check is satisfied so H1 is the ONLY failure -- otherwise the fixture goes
# red on H2 and the bypass rule under test is never what decided it.
import json as _json
prs = [ev("pr_created", "dev", 1, url="https://github.com/o/r/pull/1",
          target_branch="develop", source_branch="agent/x", sha="abc")]
wb  = [ev("writeback", "dev", 2, field="pr_url",
          value="https://github.com/o/r/pull/1",
          target="multica", issue_id="QUANT-1")]
code = [ev("code_changed", "dev", 3, files=["a.py"], diff_stat={"additions": 1, "deletions": 0})]
failing = code + prs + wb + [
    ev("review_verdict", "ocr", 4, verdict="approved", reviewer="ocr",
       findings_count=0, must_fix_count=0, severity_counts={}, category_counts={}),
    ev("review_verdict", "review", 5, verdict="approved", reviewer="review",
       findings_count=0, must_fix_count=0),
    ev("writeback", "test", 6, field="ac_judgements",
       value=_json.dumps([{"ac_id": "A1", "verdict": "pass", "reason": "ok",
                           "evidence_ref": "task/proof.txt"}]),
       target="multica", issue_id="QUANT-1"),
]

# ── #133: G15 must not fail a check a human overrode ──────────────────────
res15 = g15.check(failing + [bypass("H1")])
assert res15.passed, f"G15 still failed a bypassed H1: {res15.evidence}"
detail = res15.detail or {}
h1 = next((r for r in detail.get("checks", []) if r.get("name") == "H1"), None)
assert h1 and h1.get("bypassed"), "G15 swallowed the override -- it must be visible"
# The check's own verdict is not rewritten. `passed` is what H1 decided;
# `effective` is what a runner acts on. Collapsing the two is how an audit
# trail stops showing what the gate actually found.
assert h1.get("passed") is False, "H1's own verdict was rewritten by the override"
assert h1.get("effective") == "pass", f"H1 bypassed but effective={h1.get('effective')!r}"

# ── #148: verdict must act on `effective`, not raw `passed` ───────────────
payloads = vd.run_gates(failing + [bypass("H1")], ".")
by_id = {g["gate"]: g for g in payloads}
h15 = by_id.get("G15") or {}
assert h15.get("effective") == "pass", \
    f"verdict did not compute effective for a bypassed gate: {h15}"
comp = vd.compute(failing + [bypass("H1")], ".")
# Derived from the events, not from gate payloads: the override is on H1,
# *inside* G15, and never sets `bypassed` on the gate itself.
assert comp.get("live_bypasses"), \
    f"verdict hid the override from its report: {sorted(comp)}"
assert any(str(b.get("gate")) == "H1" for b in comp["live_bypasses"]), \
    f"the H1 override is missing from the list: {comp['live_bypasses']}"
# ...and without the override the same run must fail. A bypass that turns
# every gate green is not an escape hatch, it is a delete key.
res_no = g15.check(failing)
assert not res_no.passed, f"G15 passed with no bypass on a failing run: {res_no.evidence}"

print("bypass-ok")
PY
if BYP_OUT="$(python3 -I "$BYP_PY" 2>&1)" && printf '%s' "$BYP_OUT" | grep -q 'bypass-ok'; then
  ok "a bypass is one rule: gate keeps its verdict, runners act on effective"
else
  bad "bypass semantics disagreed across consumers: $BYP_OUT"
fi
rm -f "$BYP_PY"

# #40 — Layer 2 must not be skipped in silence. `ac = ... if ac_items else None`
# meant a development close-out with no ac_judgements at all got `ac_failed =
# False`: the AC layer was never asked and looked like it passed.
AC_PY="/tmp/quant-ac-layer2.$$.py"
cat > "$AC_PY" <<'PY'
import importlib, sys
sys.path.insert(0, ".")
fx = importlib.import_module("gates.finalize")

def ev(action, actor, seq, **data):
    return {"action": action, "actor": actor, "phase": "P7", "seq": seq, "data": data}

# A development run that wrote its metadata back and never judged an AC.
dev = [
    ev("code_changed", "dev", 1, files=["a.py"], diff_stat={"additions": 1, "deletions": 0}),
    ev("pr_created", "dev", 2, url="https://github.com/o/r/pull/1",
       target_branch="develop", source_branch="agent/x", sha="abc"),
    ev("pr_merged", "finalize", 3, url="https://github.com/o/r/pull/1",
       merge_commit_sha="deadbeef"),
    ev("branch_deleted", "finalize", 4, branch="agent/x",
       url="https://github.com/o/r/pull/1"),
    ev("writeback", "dev", 5, field="pr_url", value="https://github.com/o/r/pull/1",
       target="multica", issue_id="QUANT-1"),
    ev("writeback", "finalize", 6, field="status_done", value="done",
       target="multica", issue_id="QUANT-1"),
]
ac = fx.layer2_verdict(dev)
assert ac is not None, "no ac_judgements read as 'nothing to grade' -- Layer 2 vanished"
assert not ac["passed"], f"a close-out that never judged its ACs passed Layer 2: {ac}"
print("ac-ok")
PY
if AC_OUT="$(python3 -I "$AC_PY" 2>&1)" && printf '%s' "$AC_OUT" | grep -q 'ac-ok'; then
  ok "Layer 2 is not skipped in silence: no AC judgements is a finding"
else
  bad "Layer 2 vanished without ac_judgements: $AC_OUT"
fi
rm -f "$AC_PY"

# #38 — `handed = has(events, "handoff_enqueued")` is a global boolean: one
# handoff anywhere vouched for every unmerged PR. Without a correlation field
# on the event (it carries only next_agent/reason) the honest rule is a count:
# a handoff covers exactly one unmerged PR. Sixteen open PRs and one handoff
# is not "everything was handed off".
HND_PY="/tmp/quant-h1-handed.$$.py"
cat > "$HND_PY" <<'PY'
import importlib, sys
sys.path.insert(0, ".")
fx = importlib.import_module("gates.finalize")

def ev(action, actor, seq, **data):
    return {"action": action, "actor": actor, "phase": "P7", "seq": seq, "data": data}

def pr(n):
    return ev("pr_created", "dev", n, url=f"https://github.com/o/r/pull/{n}",
              target_branch="develop", source_branch=f"agent/{n}", sha="a")

def ho(n, who, pr_url=None, branch=None):
    d = {"next_agent": who, "reason": "over"}
    if pr_url:
        d["pr_url"] = pr_url
    if branch:
        d["source_branch"] = branch
    return ev("handoff_enqueued", "dev", n, **d)

U1 = "https://github.com/o/r/pull/1"
U2 = "https://github.com/o/r/pull/2"

cases = [
    # A handoff that NAMES the PR covers it.
    ("named-by-url",   [pr(1), ho(2, "review", pr_url=U1)], True),
    ("named-by-branch", [pr(1), ho(2, "review", branch="agent/1")], True),
    # A routing handoff names nobody. It is not a statement about a PR, and
    # treating it as one is what quietly closed H1: a dispatch fires on every
    # hand-off, so almost any real trace exempted every unmerged PR.
    ("unrelated-dispatch-does-not-exempt",
     [pr(1), ho(2, "dev", pr_url="https://github.com/o/r/pull/99")], False),
    ("bare-dispatch-does-not-exempt",
     [pr(1), ho(2, "dev")], False),
    ("one-handoff-does-not-exempt-two-prs",
     [pr(1), pr(2), ho(3, "review", pr_url=U1)], False),
    ("two-named-handoffs-cover-two-prs",
     [pr(1), pr(2), ho(3, "review", pr_url=U1), ho(4, "review", pr_url=U2)], True),
    ("no-handoff-no-merge", [pr(1)], False),
]
for label, events, want in cases:
    got = fx.check_pr_status(events, use_gh=False)["passed"]
    assert got is want, f"{label}: passed={got}, expected {want}"
print("handed-ok")
PY
if HND_OUT="$(python3 -I "$HND_PY" 2>&1)" && printf '%s' "$HND_OUT" | grep -q 'handed-ok'; then
  ok "H1: a handoff covers one unmerged PR, not every PR in the run"
else
  bad "H1 handed scoping wrong: $HND_OUT"
fi
rm -f "$HND_PY"

# #161 — the circuit breaker must open even when it cannot count. The counter
# write used to end `|| true`, so a read-only or full block directory meant
# `already_blocked` never tripped and EVERY later Stop was blocked with no way
# out — the exact wedge the breaker exists to prevent. A Stop hook's trade-off
# is fail-open.
BRK="$(mktemp -d)"
export QUANT_CONTEXT_DIR="$BRK"
mkdir -p "$BRK/.stop-blocks"
printf '4\n' > "$BRK/.stop-blocks/${MULTICA_TASK_ID:-probe}"
chmod 500 "$BRK/.stop-blocks"
BRK_OUT="$(printf '{"hook_event_name":"Stop"}' \
  | MULTICA_TASK_ID=probe-task MULTICA_AGENT_NAME=dev bash hooks/require-context.sh 2>&1)"
BRK_RC=$?
chmod 700 "$BRK/.stop-blocks"
if [ "$BRK_RC" -eq 0 ]; then
  ok "an unwritable block counter opens the circuit rather than wedging"
else
  bad "require-context blocked with an unwritable counter (rc=$BRK_RC): $BRK_OUT"
fi
unset QUANT_CONTEXT_DIR

# ── plan intake ──────────────────────────────────────────────────────────────
# Reads a description against the section-name contract and reports gaps. Two
# properties are load-bearing:
#
#   (a) a RENAMED section is one we stop reading. `## 完成判据` is not
#       `## 完成定义` — the tool must report the gap, never invent an
#       acceptance list from a heading it does not know. That invention is the
#       QUANT-18 shape the template exists to stop.
#   (b) it never writes the description. The reader of a description is a
#       human, so a human holds write authority.
echo "plan intake"
PI=bin/plan-intake

if python3 -I bin/plan_intake.py --self-test >/tmp/quant-plan-intake.$$ 2>&1; then
  ok "plan-intake pure-function fixtures ($(grep -c '^ok' /tmp/quant-plan-intake.$$))"
else
  bad "plan-intake self-test failed"
  while read -r line; do note "$line"; done < /tmp/quant-plan-intake.$$
fi
rm -f /tmp/quant-plan-intake.$$

if "$PI" --self-test >/dev/null 2>&1; then
  ok "trampoline reaches plan-intake --self-test"
else
  bad "bin/plan-intake --self-test failed through the trampoline"
fi

# (a) A renamed heading must read as a gap, not as content. Captured first:
# under `set -o pipefail`, `grep -q` closes the pipe on a match and the writer
# dies of SIGPIPE, which fails the whole pipeline and inverts the assertion.
PI_IN="$(mktemp)"
cat > "$PI_IN" <<'RENAMEDEOF'
## 目标

做 X。

## 完成判据

- [ ] 逐条跑命令

## 边界

不动 B。

## 红线

不许 C。
RENAMEDEOF

# (b) The checksum baseline is taken BEFORE any invocation. Anchoring it after
# a run would bake a first rewrite into the baseline, and then a second
# idempotent write keeps the check green — which is not the property being
# asserted. "Never writes the description" is a data-safety invariant.
PI_SUM_BEFORE="$(cksum "$PI_IN")"

PI_RC=0
PI_OUT="$("$PI" --description-file "$PI_IN" 2>&1)" || PI_RC=$?
if grep -q '完成定义 — 整段缺失' <<<"$PI_OUT"; then
  ok "a renamed section reads as a gap, not as content"
else
  bad "plan-intake accepted 完成判据 as 完成定义"
  while read -r l; do note "$l"; done <<<"$PI_OUT"
fi

# Exit contract, both halves. A tool that always returns 0 must not pass: 1 is
# the verdict "gaps remain" and is what a caller may read as a decision.
if [ "$PI_RC" -eq 1 ]; then
  ok "a description with gaps exits 1"
else
  bad "a description with gaps exited $PI_RC, expected 1"
fi

# Reading must not mutate the description.
"$PI" --description-file "$PI_IN" >/dev/null 2>&1 || true
if [ "$(cksum "$PI_IN")" = "$PI_SUM_BEFORE" ]; then
  ok "plan-intake never writes the description"
else
  bad "plan-intake modified the description it was asked to read"
fi

# --json is the machine-readable contract plan reads. A renamed or dropped key
# would keep the text checks green and silently break that reader. The set is
# compared exactly, so adding `plan_equivalent` had to land here too -- it is
# what G25 accepts instead of a plan, and it is computed by this tool rather
# than declared by an agent.
PI_JSON="$("$PI" --description-file "$PI_IN" --json 2>&1 || true)"
if printf '%s' "$PI_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert set(d) == {"sections", "checklist", "plan_equivalent"}, sorted(d)
assert isinstance(d["sections"], dict) and d["checklist"], d
assert "目标" in d["sections"] and "实施时定稿项" in d["sections"], sorted(d["sections"])
assert isinstance(d["plan_equivalent"], bool), d["plan_equivalent"]
assert d["plan_equivalent"] is False, "a gap-ridden description is not plan-equivalent"
' 2>/dev/null; then
  ok "plan-intake --json carries sections and checklist"
else
  bad "plan-intake --json contract is broken"
  while read -r l; do note "$l"; done <<<"$PI_JSON"
fi

# Exit 2 is usage/IO error — never 1, which means "gaps remain".
PI_BAD_RC=0
"$PI" --description-file /nonexistent/plan-intake-$$ >/dev/null 2>&1 || PI_BAD_RC=$?
if [ "$PI_BAD_RC" -eq 2 ]; then
  ok "an unreadable description is exit 2, not a gap verdict"
else
  bad "an unreadable description exited $PI_BAD_RC, expected 2"
fi
rm -f "$PI_IN"

# Exit contract, the filled half.
PI_FULL="$(mktemp)"
cat > "$PI_FULL" <<'FULLEOF'
## 目标

做 X。

## 交付物

- `a.py` — 改 X

## 完成定义

- [ ] 跑 ruff，期望退出码 0

## 边界

不动 B。

## 红线

不许 C。
FULLEOF
RC=0; "$PI" --description-file "$PI_FULL" >/dev/null 2>&1 || RC=$?
if [ "$RC" -eq 0 ]; then
  ok "a fully-filled description exits 0"
else
  bad "a fully-filled description exited $RC, expected 0"
fi
rm -f "$PI_FULL"

# The section names are a three-way contract (template table, plan_intake
# tuples, verify). Drift in any one of them is a silent false green: a renamed
# heading stops being read. Assert the tuples against the template's own table
# so the two cannot part company.
if python3 - <<'SECTEOF'
import re, sys
from pathlib import Path
sys.path.insert(0, "bin")
import plan_intake as pi

text = Path("templates/issue-description.md").read_text(encoding="utf-8")
req, opt = [], []
for name, must in re.findall(r"^\|\s*`(##\s+[^`]+)`\s*\|\s*([是否])\s*\|", text, re.M):
    name = name.replace("##", "").strip()
    (req if must == "是" else opt).append(name)
if tuple(req) != pi.REQUIRED_SECTIONS:
    print(f"template required {req} != plan_intake {list(pi.REQUIRED_SECTIONS)}")
    sys.exit(1)
if tuple(opt) != pi.OPTIONAL_SECTIONS:
    print(f"template optional {opt} != plan_intake {list(pi.OPTIONAL_SECTIONS)}")
    sys.exit(1)
SECTEOF
then
  ok "plan_intake section tuples match the template's table"
else
  bad "plan_intake section tuples drifted from the template's table"
fi

# Scaffolding is DERIVED from the template's fenced skeleton. If the fence is
# deleted or the template moves, `load_template_scaffold()` returns empty and
# the placeholder rule silently degrades to span-only — the pre-fix behaviour,
# with no signal. Assert the derivation actually yields something.
if python3 - <<'SCAFFEOF'
import sys
sys.path.insert(0, "bin")
import plan_intake as pi
known = pi.load_template_scaffold()
if not known:
    print("load_template_scaffold() returned empty — placeholder rule has degraded")
    sys.exit(1)
print(f"scaffold lines derived from the template: {len(known)}")
SCAFFEOF
then
  ok "plan_intake derives scaffolding from the template"
else
  bad "plan_intake scaffolding derivation returned nothing"
fi

# The assembled copy is what an agent actually runs. The self-test above runs
# the repo copy, so a copy regression in daemon-harness.sh would leave verify
# green while every assembled run failed to find plan_intake.py.
if [ -x "$WS/bin/plan-intake" ] && "$WS/bin/plan-intake" --self-test >/dev/null 2>&1; then
  ok "assembled plan-intake runs its self-test"
else
  bad "assembled bin/plan-intake cannot run --self-test"
fi

if bin/dqc-dispatch --self-test >/dev/null 2>&1 \
   && [ -x "$WS/bin/dqc-dispatch" ] \
   && "$WS/bin/dqc-dispatch" --self-test >/dev/null 2>&1 \
   && [ -x "$WS/bin/dqc-refetch" ]; then
  ok "dqc-dispatch self-test and assembled dqc/ binaries pass"
else
  bad "dqc-dispatch self-test or assembled bin/dqc-* failed"
fi

# The harness is a thing with claims of its own -- a ladder table, a count of
# gates, a set of links, contracts, commands, definitions -- and nothing graded
# them. `verify.sh` grades the work agents do; this grades the harness against
# its own descriptions. One level up, same problem: a claim that greps to
# nothing.
echo "harness audit"
HA_RC=0
HA="$(python3 -I scripts/harness_audit.py 2>&1)" || HA_RC=$?
if [ "$HA_RC" -eq 0 ] && printf '%s' "$HA" | grep -q '^harness_audit: clean'; then
  ok "harness_audit: the harness matches its own descriptions"
else
  bad "harness_audit (rc=$HA_RC): $(printf '%s' "$HA" | head -3 | tr -d '\n' | head -c 300)"
fi

# And it must fail loudly rather than quietly stop looking. An audit that
# exits 0 because a directory it needs is gone is the false green it exists
# to prevent -- so run it once with gates/ out of reach and demand a 2.
HAT="$(mktemp -d)"
mkdir -p "$HAT/scripts" "$HAT/rules"
cp scripts/harness_audit.py "$HAT/scripts/"
printf '# x\n' > "$HAT/rules/x.md"
HA_RC=0
HA="$( (cd "$HAT" && python3 -I scripts/harness_audit.py) 2>&1)" || HA_RC=$?
if [ "$HA_RC" -eq 2 ]; then
  ok "harness_audit: a missing gates/ is exit 2, not a clean bill of health"
else
  bad "harness_audit without gates/ returned $HA_RC, expected 2"
fi
rm -rf "$HAT"

echo
if [ "$FAIL" -eq 0 ]; then
  echo "verify: all checks passed"
else
  echo "verify: FAILED" >&2
  exit 1
fi
