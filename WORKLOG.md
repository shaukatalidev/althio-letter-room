# Work log

A rough, honest picture of where the time went. Commit timestamps are the cross-check.

**What this captures:** keyboard sessions, roughly per block of work.
**What it misses:** thinking done away from the keyboard, reading docs on another device.

| When (local) | Duration | What |
|---|---|---|
| 2026-12-16 → 04:18 | | Read the brief and the pack. Wrote the HLD. Initialised the repo with the pack guard (`50d5f46`). |
| 2026-12-16 → 19:11 | | Planned and wrote the `sim` and `app` schemas: frozen plans, write-once outcomes, one open approval per letter, outbox. Migration runner and schema tests (`5d7990f`). |
| 2026-12-16 → 19:32 | | Added hatchet-lite to Compose. Ran five Hatchet spikes (timeouts include waits, waits survive a worker and engine restart, CEL `input`, child-key replay, ~28s reassignment after SIGKILL, scoped early events). Wrote the workflow spec (`7aeaade`). |
| 2026-12-16 → 20:25 | | Built the three simulators: atomic idempotency keys, scheduled and manual faults, rate-limited Sleigh, effect logs exported from the DB. The worker's HTTP client maps each failure to retry, wait or give up (`07ad81b`). |
| 2026-12-16 → 22:21 | | Planned and built the six Hatchet tool tasks (three effects, three undos) with per-attempt recording for the desk. Real-engine tests, including a worker that kills itself after the Workshop commits (`328e5ba`). |
| 2026-12-17 → 02:20 | | Built the `letter` durable parent: read → decide → ask an Elf (remind, escalate, expire) → reserve → build → book, with undo on permanent failure. Policy, rule-based no-key reader, first-Elf-wins approvals. Crash tests kill the worker mid-letter and while it waits for an Elf; net effects stay 1/1/1. 104 tests pass (`fa1f0b4`). |

Times are when each block was committed; durations to be filled in.

## Next (2026-12-17)

- Claude reader: `live` / `record` / `replay` modes, catalog-constrained output, a reply writer that never promises a toy.
- Outbox dispatcher, stuck-letter sweeper, and the pack runner, then the first flag run.
- Eval set (30+ letters) with a scorecard command.
- The Elf's desk, `make up` from a clean clone, README and the hand-in pieces.
