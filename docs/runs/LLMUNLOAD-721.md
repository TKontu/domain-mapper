# LLMUNLOAD-721: a local LLM run unloads its own model (round 722/A1, 2026-12-13)

`scripts/llm_run.py` stands in for `gq run` for every run with an `llm=` claim. Usage and the manual
step: `.agent/supervisor.md`, "Local LLM runs".

- Order: lease granted, command, unload of each leased model, lease released. A signal goes to the
  command and its children first. The exit code is the command's own (128 + N after signal N).
- The address is built in one function, which refuses an empty or malformed id.
- The model stays loaded, and the run says so, when another granted lease holds it, when the broker
  cannot be read, or when our own lease is gone.

Premises, checked on this box: `gq run` passes SIGINT and SIGTERM on and the lease stays granted
until the command has ended (seen with a 1-CPU lease); `/state` lists id, state and claims of each
lease; no tracked code takes an `llm=` claim.

Live proof, 0 USD, one 10-minute lease on a free card, model `c2.qwen3.5-4b`, one 8-token call:

| Moment | This run's model | Other model on the other card |
| --- | --- | --- |
| before the call | not loaded | loaded |
| while loading (4 min 38 s) | loading | loaded, then unloaded by its own project, by id |
| after the call, in the lease | ready | gone |
| after the helper | gone (unload took 2.1 s) | gone |

The proxy log shows that project's own unload call, and both models loaded side by side before it.
So this run's load evicted nothing; its unload named its own model only. No other model was loaded at
the moment of the unload, so "the others stay" rests on the address and the tests, not on sight.
seen: `.agent-runs/722/live/unload/proof.log`, `proxy-log-excerpt.txt` (private).

Residuals: a lease granted between the broker check and the unload call (milliseconds) is not seen;
use of a model without a lease is not seen either; SIGKILL needs the manual step.
