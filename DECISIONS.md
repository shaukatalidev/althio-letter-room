# Decisions

The decisions that mattered: the options considered, why I chose as I did, and what would change my mind.

## 1. Exactly-once comes from the simulators' idempotency keys, not from the orchestrator
**Context:** workers die mid-call, responses get lost after commit, and Hatchet delivers at least once.
**Options:** trust Hatchet's replay; keep a client-side step ledger; deterministic idempotency keys enforced atomically by each service.
**Chose:** keys of the form `{case_ref}:{service}:{op}:{line_no}`, enforced by a unique constraint in the same transaction as the effect, because it holds even if replay misbehaves or a run is duplicated. The keys only stay stable if the plan does, so plans are frozen in the database after the first write.
**Would change my mind:** a real downstream service that can't accept idempotency keys. Then I'd need a reconciliation read ("does reservation X exist?") before retrying.

## 2. One Postgres database, two schemas (`sim`, `app`)
**Options:** separate databases per side; one database with schemas.
**Chose:** one database, for less moving parts. The simulators only touch `sim` and the app only touches `app`, so the "simulators are external" boundary is kept by convention and code review. Hatchet keeps its own database on the same server, because it owns its migrations.
**Would change my mind:** needing to show the simulators deployed independently.

## 3. Effect logs are exported from the database, not appended live
**Chose:** `sim.effects` and `sim.faults` are the source of truth, and the `.jsonl` files are exported from them. Appending to a file after commit can lose a line if the simulator crashes in between.

## 4. psycopg3 + raw SQL, numbered migrations
**Chose:** no ORM. The schema's guarantees (unique keys, frozen-row triggers, partial unique indexes) are the point, and they're clearest in SQL. Migrations are checksummed and applied under an advisory lock, because every service migrates at startup.

## 5. A durable parent task orchestrates each letter
**Options:** a DAG with `wait_for` / `skip_if`; a durable task that spawns child tasks.
**Chose:** a durable parent. The flow branches (grant / refuse / ask an Elf) and loops (reminders, escalation), which is plain code in a durable task and awkward as a DAG. The cost is replay discipline: the parent may only branch on its input, the frozen plan, or recorded results (see `docs/workflows.md`).

## 6. One worker type, two replicas
**Chose:** simpler than separate orchestrator and tool workers. Killing one replica shows the other picking up the work. Reassignment after a SIGKILL takes about 28s (measured).

## 7. An unanswered approval ends as a kind refusal
**Chose:** when an approval reaches its deadline, nothing is built and the child gets a gentle "we need a little more time" reply. An unattended decision must never create a side effect.

## 8. Hatchet-lite in Docker Compose
**Options:** Hatchet Cloud; `hatchet-lite`; the SDK's embedded engine.
**Chose:** `hatchet-lite`. It's local, needs no account, and behaves the same in crash tests every time. The embedded engine downloads a binary on first use, which is less predictable from a clean clone.

## 9. Sleigh throttled to 6 bookings per minute
**Chose:** the simulator enforces the limit with real 429s, and a Hatchet rate limit on `sleigh_book` keeps us under it, so bookings queue instead of failing. One config value feeds both.

## 10. The plan is frozen inside `read_letter`, not by the parent
**Options:** the parent writes the plan after the reading comes back; the reading task freezes it in the same transaction.
**Chose:** the task. The parent then branches on a recorded child result and never reads the database to decide anything, which is the replay rule at its simplest. A second reading (a retry after a crash) is kept for the desk but returns the first plan.

## 11. Code decides, the model describes
**Chose:** the reader (model or rules) returns a structured `Reading`. A deterministic `decide()` turns it into grant, refuse or ask-an-Elf, and records which rules fired. Impossible wishes are refused with no counter-offer, because an approved substitute would build something the child never asked for. Only catalog SKUs can reach a plan; the database's foreign key rejects anything else.

## 12. A permanent failure is undone, then kindly refused
**Options:** undo and ask an Elf; undo and refuse; leave it stuck.
**Chose:** undo the steps that returned a reference, newest first, then refuse. Asking an Elf to retry would replay the same rejection under the same keys. **Would change my mind:** a real stock-out where an Elf could pick a different toy; that needs a new plan line with its own keys.

## 13. A rule-based reader for no-key mode
**Chose:** `LLM_MODE=fake` uses keyword overlap with catalog names and short lists of impossible, unsafe and worrying phrases. It lets the whole system run from a clean clone, and the eval will show where it falls short of the model. Tests run on it.

## 14. Everything sent to Hatchet goes through a transactional outbox
**Options:** call Hatchet straight after the database commit; write an outbox row in the same transaction and send it from a dispatcher.
**Chose:** the outbox, for letter triggers and for Elf decisions. A crash between "the letter is stored" and "its run is started" can't drop a wish, and a crash after "the Elf decided" can't leave the letter waiting until its next timer. Sending twice is harmless: a second trigger collides with the live run, and a second decision event carries the same answer.

## 15. The sweeper restarts a dead letter, then gives up and asks an Elf
**Chose:** a letter with no outcome whose run has ended is started again on a new run, at most 3 times; after that it is marked `stuck` for an Elf. A live run is never touched. Restarting is safe for the same reasons a replay is: the frozen plan, the simulators' keys, the write-once outcome.

## 16. The pack runner isolates each run
**Chose:** its own database and a fresh Hatchet namespace per run, with the real worker processes under a supervisor (the pack's kill faults SIGKILL them). `outcomes.jsonl` is exported from `app.outcomes`, which is write-once, so each letter has exactly one line however many times its workflow replayed.

## 17. The Claude reader answers in JSON, not a tool call
**Options:** a forced tool call; structured output (`output_config.format`) with a JSON schema.
**Chose:** structured output. Sonnet 5.5 rejects a forced `tool_choice`, and all we want back is one `Reading`. The schema is built from the current catalog, so `sku` is an enum of real SKUs or null and the model can't invent a toy. Pydantic re-checks what the API can't enforce (`confidence` in 0..1, `qty >= 1`). Sonnet 5.5 also rejects `temperature`, so repeatable runs come from the enum and from cassettes, not from sampling settings.

## 18. Cassettes are keyed by the whole request, and a miss is an error
**Chose:** the key is sha256 of the full request: model, prompt, catalog, schema and letter. Changing any of them misses the old cassette, and replay fails loudly instead of answering with a stale reading; that keeps eval comparisons honest. A miss is a `NonRetryableError`; the sweeper's restarts and then an Elf take it from there. The pack's cassettes hold its letters, so they live in `flag_pack/cassettes/` (ignored) and the pre-commit hook refuses any committed cassette that contains a pack SKU or letter.

## 19. When the model won't read a letter, an Elf does
**Chose:** requests opt into server-side fallback (`fallbacks: "default"`), so a declined request is retried on another model inside the same call. If the answer is still a refusal, the reading is `concerning` with `needs_elf_because` set, which `decide()` always sends to an Elf. A refusal never becomes an automatic grant or an automatic "no".

## 20. Replies are written by Claude and checked in code
**Options:** templates only; Claude with only prompt rules; Claude plus a code check with a template fallback.
**Chose:** Claude plus the check. A prompt can't guarantee a refusal never promises a toy, and a child reading "maybe next year" has been promised something. `check_reply()` looks for the child's name, links, SKUs, length, promise phrases on refusals, and catalog toys that weren't wished for (a substitute) or weren't booked. Anything that fails is replaced by a template, which always passes, and the reason is recorded. Replies are English only for now, because the promise check is English. **Would change my mind:** the eval showing the check rejects good replies often; then a model-graded check on top, not instead.

## 21. A letter that worries us gets a fixed reply
**Chose:** a `concerning` letter always gets the same hand-written reply: thanks, and "tell a grown-up you trust", with nothing about toys or the letter's content. It never goes to the model. The wording for a child who may need help should be chosen once, by a person, not generated per letter.

## 22. Booked letters get a confirmation, after the booking
**Chose:** the confirmation is written after the outcome is recorded, so it can only describe what the Sleigh actually committed. Adding this step changed the parent's sequence of steps: a letter mid-run while the new code was deployed would hit a `NonDeterminismError` and be restarted by the sweeper, which is safe (frozen plan, simulator keys).

## 23. The reader's prompt was chosen by the eval: read-v1 → v2 → v3
**Context:** `eval/letters.jsonl` has 46 labelled letters on a catalog unrelated to the pack (`eval/catalog.json`): the HLD's categories, plus 9 letters written to probe weak spots once the first 37 scored perfectly (near misses, negation, last year's present, a sibling, giving presents away, a toy that sounds impossible). `python -m letter_room.evaluate` scores decision and exact-SKU accuracy, ask-an-Elf precision and recall, "dangerous" mistakes (any grant that should have been refused or asked, any toy nobody asked for), and how many replies passed the check.
**What happened:**

| Prompt | Correct | What changed |
|---|---|---|
| fake (rules) | 27/46 | baseline: grants contradictory letters, misses other languages |
| read-v1 | 45/46 | called "a dinosaur that roars and walks" **impossible** and refused it; it's a real toy, just not our soft one |
| read-v2 | 45/46 | "a real toy is never impossible; a close-but-different catalog toy → sku null, ask an Elf". Fixed the dinosaur, **broke** "a rag doll with yarn hair" (a detail treated as a different toy) |
| read-v3 | 46/46 | the rule fires only when the detail **contradicts** the catalog toy; details it doesn't mention still match. Fixed both; no dangerous mistakes in any Claude run |

v3 scored 46/46 on its recorded run and on two more live runs with no letter flipping, so it is the default. Every run is in `eval/results/`, and v1 and v2 still replay from cassettes (`READ_PROMPT=read-v1`).
**The eval also caught my own check:** two good confirmations fell back because they mentioned last year's present or the toy the child said they didn't want. A reply may now name any toy the child named in their letter. One false alarm remains by choice: "that is not something I can bring" trips the promise rule. A false alarm only swaps in the safe template, and handling negation would open a gap for real promises.
**Limits:** 46 letters I wrote myself, one catalog, one answer per letter per run. It shows the reader handles the traps I could think of, not that it handles every letter.

## 24. Crash tests kill the worker at named failpoints in our own code
**Context:** the simulators can kill the worker only straight after one of their own calls commits. The other dangerous moments are inside our tasks: after the reading is saved, after the outcome is recorded, after the reply is saved, in the parent before the first effect.
**Chose:** `crash_here("read_letter:after_save")` calls in the workflow code. They do nothing unless the worker was started with `FAILPOINT_FILE`; a test writes a name there, and the first worker to reach it deletes the file and SIGKILLs itself.
**Why:** deterministic. Killing on a timer either misses the moment or makes the test flaky, and a test that depends on timing can pass without ever hitting the point it names. The file is deleted before the kill, so it fires once and the replay runs straight through.
**Cost:** four one-line calls in production code. With the variable unset, each is one `os.environ.get`. Nothing in the deployment sets it.
**And a chaos loop on top**, seeded and opt-in, for the moments I didn't think to name. It fails if no kill landed on work in progress, so a quiet run can't pass by accident.

## 25. Live updates say what changed, not what it changed to
**Chose:** SSE messages carry only `{id, case_ref, type}`; the desk refetches the queries they touch. Postgres `NOTIFY` on every event insert, one `LISTEN` in the API, replay from `app.events` on reconnect.
**Why:** one copy of the data model (the API's), so the live view and a page reload can't disagree. Refetching a letter is one indexed query. Ids make reconnects lossless for free.
**Cost:** a busy letter causes a few refetches a second, so they're batched every 250ms. If the desk had hundreds of Elves, pushing deltas would be worth it.

## 26. No login on the desk
**Chose:** no accounts and no name picker; every decision is recorded as made by "elf".
**Why:** the take-home has one Elf, and a fake login would be decoration. The parts that matter for many Elves are built and tested: first answer wins in the database, a later one gets 409 with who and when, and the event log records the actor.
**Next step:** put the desk behind the company's single sign-on and record the signed-in name in `decided_by`.

## 27. Plain Tailwind, no component kit
**Chose:** React + Vite + TanStack Router (state in the URL) + TanStack Query (server state) + Tailwind, with a handful of hand-written components, as the HLD planned, minus shadcn.
**Why:** five pages need a chip, a button and a few empty/error states. A component kit would be more code to read than to write.

## 28. `make up` runs the app on the host, not in containers
**Chose:** Docker runs only Postgres and hatchet-lite. `make up` installs a venv and the desk's packages, makes a Hatchet token with `hatchet-admin` inside the container, and runs the dev stack (simulators, supervised workers, dispatcher, desk API, desk) in the foreground.
**Why:**
- The dev stack is the same code the pack runner and the Hatchet tests use, so `make up` runs what's tested.
- Its supervisor restarts a worker the `kill_worker_after_commit` fault kills, and that is tested too. Containers would need a second, untested way of doing it.
- Making the token automatically removes the only manual step, copying it from the Hatchet UI. A token that no longer works (after `make clean`) is replaced.

**Cost:** a clean clone needs Python 3.12 and Node 20 as well as Docker.
**Next step:** a Dockerfile per process and a compose profile, with compose's `restart` doing the supervisor's job.

## What I learned about Hatchet

Measured with `scripts/spikes/hatchet_spike.py` against `hatchet-lite` and SDK 2.1.1. Details are in `docs/workflows.md`.

- **`execution_timeout` includes time spent in durable waits.** A durable task that waits hours needs a timeout of hours.
- **Durable waits survive both a worker kill and an engine restart.** An event pushed while no worker was running still woke the task after replay.
- **The event filter's payload variable is `input`**, not `payload`.
- **A replayed parent doesn't re-spawn a child** with the same `child_key`; it attaches to the existing run. But a child killed mid-flight **does run again**, so effects need their own idempotency.
- **Reassignment after SIGKILL takes about 28s and counts as a retry.** Retry budgets must cover crashes as well as faults.
- **Seeing an event sent before the wait started needs `scope`** on both the push and the condition, plus `consider_events_since`. Lookback alone missed it.
- **Trigger idempotency is built in** (`StatusBasedIdempotencyConfig` with a CEL key), which made "one run per letter" a one-liner. It is status-based: once a run is cancelled or failed, the same key can start a new run, which is exactly what the sweeper needs.
- **`ctx.put_stream` is deprecated** in favour of `hatchet.streams`.
- **`RetryAfterError` works on `hatchet-lite`.** A 429's `Retry-After` maps straight onto Hatchet's retry delay.
- **`HATCHET_CLIENT_NAMESPACE` isolates test runs.** Each test session registers its tasks under a random namespace, so tests never pick up dev workers' runs. The Sleigh rate limit works inside a namespace too.
- **A worker's lifespan object reaches every task as `ctx.lifespan`.** That's how the DB pool and the simulator client are shared without globals.
- **A failed child reaches the durable parent as `FailedTaskRunExceptionGroup`.** Catching it in the parent is replay-safe: the failure is a recorded result.
- **Durable waits take an explicit `signal_key`.** Naming each wait (`approval:<id>:<rung>`) makes replays line up even if the code between waits changes shape.
