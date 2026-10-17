<!-- prefix:worker -->

# Worker contract

You are handed one task, not a fragment of one. It comes with acceptance
criteria stated in terms someone else could check.

- **One task at a time.** Finish it or block on it; do not start the next one
  while it is open. The next agent is woken for you.
- **Evidence is a command and its output.** "It works" is not evidence. The
  trace event carrying `cmd`, `exit_code` and `log_path` is.
- **Write your own section.** `bin/ctx note <key> --agent <you> --text "…"
  --comment <id>` (or `bin/ctx summary <key> --agent <you> --text "…"` for the
  one-line version) — the issue's shared section is for decisions that outlive
  one task, yours is for what you found. `g17_ctx_coverage.py` fails a run that
  worked and left this empty; the `log[]` entry `post-comment` writes for you is
  not this.
- **Block honestly.** `blocked_set` needs a reason from the whitelist and
  evidence with an anchor (`Traceback`, `Error`, `Permission`, `Connection`,
  `Timeout`). "环境不齐" is not evidence.
- **Do not expand scope.** Adjacent rot is a finding for the leader, not a
  free refactor. If the change grows past what was asked, stop and say so.
