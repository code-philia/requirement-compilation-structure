# plusplus debug records

The compiler records each run inside its output workspace. Git commits capture
workspace files and `.arc` JSON artifacts at stage and requirement checkpoints.
Commit messages include the run, stage, step, requirement IDs, result status,
and the byte range and SHA-256 digest for each log segment added since the
previous checkpoint.

Append-only logs remain in the workspace as `compiler.log`, `model_calls.jsonl`
and `compilation_events.jsonl`. Keeping byte ranges in commit metadata avoids
copying the full logs into every checkpoint. Each model call record carries its
stage and active requirement IDs. Image payloads are represented by length and
digest in `model_calls.jsonl`; compressed image artifacts remain under `.arc`.
When detailed model logging is enabled, readable request and response files are
also written under `.arc/model_logs`.

At the end of compilation, `.arc/diagnostic_report.json` and
`.arc/diagnostic_report.md` summarize explicit failed checks and requirements
whose persisted stage records are incomplete. Checkout, bisect and interactive
history queries are not part of this recording module yet.
