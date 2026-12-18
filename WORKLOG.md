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
| 2026-12-17 → 13:46 | | Claude reader (`claude-sonnet-5-5`): structured output with a catalog-enum schema, the letter as data, refusals to an Elf, request-hash cassettes for record/replay. Pack cassettes stay in the ignored pack folder; the hook refuses cassettes with pack content. Recorded 10 demo letters; flag run read by Claude, then replayed with no key: same flag (`3b44678`). |
| 2026-12-17 → 14:44 | | Claude reply writer: a fixed reason code instead of internal text, a code check on every reply (name, no promises or substitutes, only booked toys) with a template fallback, a fixed hand-written reply for letters that worry us, and confirmations for booked letters written after the booking. Flag run recorded and replayed: all 12 replies from Claude, none fell back, same flag. 160 tests pass (`7f07409`). |
| 2026-12-17 → 15:48 | | Eval: 46 labelled letters on their own catalog, a scorecard (decision and SKU accuracy, ask-an-Elf precision/recall, dangerous mistakes, reply checks) with run-to-run diffs. Fake 27/46; read-v1 45/46 (a battery dinosaur called impossible); read-v2 fixed it but broke a detail-only match; read-v3 46/46 on three runs, now the default. The eval also caught two false alarms in the reply check. Reader prompt now cached once per catalog. Demo and pack re-recorded, same flag. 166 tests pass (`aff0aec`). |
| 2026-12-18 → 00:55 | | Crash suite: the worker is SIGKILLed after each service commits, during an undo, and at four failpoints in our own code (before the first effect, after the reading, the outcome and the reply). Every letter still ends exactly once: effects net to the outcome, one outcome, one reply, one plan. The engine is restarted while a letter waits for an Elf who answers with everything down (opt-in). A seeded chaos loop kills random workers among eight letters and fails if no kill hit work in progress; five seeds passed. 172 tests pass (`1f107a9`). |
| 2026-12-18 → 16:50 | | The Elf's desk: a FastAPI desk API over the same database (inbox views, letter page with every tool call and retry, first-Elf-wins answers with a 409 for the late Elf, fault switches) and a React desk (inbox, letter timeline, approval queue with keys, power cable). Every event row notifies Postgres; the API holds one LISTEN and streams it over SSE, replaying missed events by id on reconnect. Statuses read in plain words ("The Workshop didn't answer in time, trying again (try 3 of 13)"). No login. API, SSE and end-to-end desk tests; 8 front-end tests (`1e2ca48`). |
| 2026-12-18 → 17:01 | | `make up`: from a clean clone it creates `.env`, installs the venv and the desk, starts Postgres and Hatchet, makes a Hatchet token with hatchet-admin (replacing one Hatchet no longer accepts) and runs the dev stack with the desk. Child processes get their own session so Ctrl-C stops them in order instead of racing the worker supervisor. Tried on a fresh clone: a letter booked through the desk, a second run skipped setup, `make test` and `make eval` (46/46, no key) passed. The clean clone also caught that `pip install -e .` failed without a package list in `pyproject.toml`. `make test` running the integration tests before the Hatchet ones showed their catalog kites leaking into a crash test (a kite letter became a question for an Elf); the Hatchet tests now get their own database. 181 tests pass (`b5c43a7`). |

Times are when each block was committed; durations to be filled in.

## Next (2026-12-18)

- The final flag run, with its logs committed.
- README, AI_USAGE, transcripts and demo.
