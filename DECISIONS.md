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

## What I learned about Hatchet

Measured with `scripts/spikes/hatchet_spike.py` against `hatchet-lite` and SDK 2.1.1. Details are in `docs/workflows.md`.

- **`execution_timeout` includes time spent in durable waits.** A durable task that waits hours needs a timeout of hours.
- **Durable waits survive both a worker kill and an engine restart.** An event pushed while no worker was running still woke the task after replay.
- **The event filter's payload variable is `input`**, not `payload`.
- **A replayed parent doesn't re-spawn a child** with the same `child_key`; it attaches to the existing run. But a child killed mid-flight **does run again**, so effects need their own idempotency.
- **Reassignment after SIGKILL takes about 28s and counts as a retry.** Retry budgets must cover crashes as well as faults.
- **Seeing an event sent before the wait started needs `scope`** on both the push and the condition, plus `consider_events_since`. Lookback alone missed it.
- **Trigger idempotency is built in** (`StatusBasedIdempotencyConfig` with a CEL key), which made "one run per letter" a one-liner.
- **`ctx.put_stream` is deprecated** in favour of `hatchet.streams`.
- **`RetryAfterError` works on `hatchet-lite`.** A 429's `Retry-After` maps straight onto Hatchet's retry delay.
- **`HATCHET_CLIENT_NAMESPACE` isolates test runs.** Each test session registers its tasks under a random namespace, so tests never pick up dev workers' runs. The Sleigh rate limit works inside a namespace too.
- **A worker's lifespan object reaches every task as `ctx.lifespan`.** That's how the DB pool and the simulator client are shared without globals.
- **A failed child reaches the durable parent as `FailedTaskRunExceptionGroup`.** Catching it in the parent is replay-safe: the failure is a recorded result.
- **Durable waits take an explicit `signal_key`.** Naming each wait (`approval:<id>:<rung>`) makes replays line up even if the code between waits changes shape.
