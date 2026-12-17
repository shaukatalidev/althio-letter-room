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
| 2026-12-17 → 13:05 | | Finished the letter workflow end to end with the fake reader. A transactional outbox carries run triggers and Elf decisions; the stuck-letter sweeper restarts dead runs and gives up after three. Added a dev stack and an Elf CLI for trying letters by hand, and a pack runner with its own database and Hatchet namespace. First flag run: 12 letters, all 8 faults fired, 2 workers killed and restarted, flag verified. 123 tests pass (`5ea8759`). |
| 2026-12-17 → 13:46 | | Claude reader (`claude-sonnet-5-5`): structured output with a catalog-enum schema, the letter as data, refusals to an Elf, request-hash cassettes for record/replay. Pack cassettes stay in the ignored pack folder; the hook refuses cassettes with pack content. Recorded 10 demo letters; flag run read by Claude, then replayed with no key: same flag. |

Times are when each block was committed; durations to be filled in.

## Next (2026-12-18)

- Reply writer with Claude that never promises a toy. Then the final flag run (logs committed with it).
- Eval set (30+ letters) with a scorecard command.
- The Elf's desk, `make up` from a clean clone, README, AI_USAGE, transcripts and demo.
