# Hatchet workflows: spec

The contract for every task: input, output, settings and failure behaviour. Grounded in the spikes below (`scripts/spikes/hatchet_spike.py`, Hatchet SDK 2.1.1 + `hatchet-lite`).

## Spike results (2026-12-16)

| # | Question | Result | Consequence |
|---|---|---|---|
| 1a | Does `execution_timeout` count time spent in a durable wait? | **Yes.** A task with a 20s timeout waiting on a 60s sleep was cancelled at 20s → `FAILED`. | `letter` needs a timeout longer than the whole approval ladder plus processing. |
| 1b | Does a durable wait survive killing the worker *and* restarting the engine? | **Yes.** The event was pushed while no worker was running; the new worker replayed the task (`invocation_count` 2) and woke with the event. | Approval waits can last hours safely. |
| 2 | What is the event payload called in a `UserEventCondition` expression? | **`input`** (`input.tag == 'x'` matched; `payload.tag` never did). Non-matching waiters stayed asleep. | Filter: `input.approval_id == '<id>'`. |
| 3 | After a kill, does the replayed parent re-spawn a child with the same `child_key`? | **No.** The replay attaches to the existing child run (one child run id). The child itself **re-executes** if it was killed mid-flight. | Children must be idempotent at the effect level (simulator keys). The parent gets one result. |
| 4 | How is a SIGKILLed task recovered? | Reassigned to a live worker **~27–28s** after the kill, same task run id, and it **counts as a retry** (`retry_count` 0 → 1). | Tool-task retry budgets include crashes. Crash tests must allow about 30s per kill. |
| 5 | Is an event pushed *before* the wait starts seen? | Only with **`scope` on both the push and the condition** plus `consider_events_since`. Without a scope, the early event was missed even with lookback. | Push `elf:decision` with `scope=case_ref`; the wait uses the same scope and `consider_events_since=approval.created_at`. |

## Rules for the durable parent

A durable task's code **runs again from the top** on replay. Recorded steps (child spawns, waits) return their stored results, and a different sequence raises `NonDeterminismError`. So the parent may only branch on:

1. its input,
2. the **frozen plan** (`app.plans`, written once), and
3. results Hatchet recorded (child outputs, wait results).

Anything that can change between executions, such as "has the Elf already decided?" or "did the expiry update win?", is read **inside a child task**, so its answer is recorded. Every database write in the parent must be idempotent, because it runs again on replay.

Exactly-once never depends on these rules. The simulators' idempotency keys and the frozen plan stop any double effect on their own. The rules keep replays clean and cheap.

## Topology

- One worker type (`letter-worker`), **2 replicas**, running every task below. Killing one leaves the other to pick up reassigned work.
- `hatchet-lite` in Docker Compose. Hatchet uses its own `hatchet` database on our Postgres server.
- The outbox dispatcher (`letter_room/outbox.py`) sends letter triggers and `elf:decision` events to Hatchet. It runs as a thread in whatever process hosts it: the dev stack and the pack runner today, the API later. It is not a Hatchet task, because it is what starts Hatchet work.

```
letter (durable)
 ├─ read_letter ............. LLM reading + decide() + freeze plan, one transaction
 ├─ [ask_elf] open_approval → wait(elf:decision | sleep) ×3 rungs → close_approval
 ├─ [refuse]  write_reply ... LLM
 ├─ [grant]   per line: stockroom_reserve → workshop_build → sleigh_book
 │            permanent failure: undo in reverse, then a kind refusal
 ├─ finalize_letter ......... outcome, written once
 └─ [booked]  write_reply ... LLM confirmation, after the outcome
stuck_sweeper (cron)
```

## Tasks

Models live in `letter_room/workflows/models.py`. Every task writes its progress to `app.steps`, `app.tool_calls` and `app.events`, so the desk sees it live.

### `letter` (durable task)

```python
class LetterInput(BaseModel):
    case_ref: str
    child_name: str
    body: str
    source: Literal["pack", "eval", "manual", "api"]

class LetterResult(BaseModel):
    case_ref: str
    outcome: Literal["booked", "refused"]
    decision: Literal["grant", "refuse", "ask_elf"]
    sku: str | None
    approval: ApprovalSummary | None        # id, status, decided_by
    refs: dict[str, str]                    # reservation / build / booking ids
```

| Setting | Value | Why |
|---|---|---|
| `idempotency` | `StatusBasedIdempotencyConfig(key_expression="input.case_ref")` | One run per letter. A duplicate trigger raises `IdempotencyCollisionError`. |
| `execution_timeout` | `APPROVAL_DEADLINE + 6h` (30h by default) | Spike 1a |
| `retries` | 0 | Replay is the recovery mechanism; children do the retrying |
| `eviction_policy` | ttl 5 min | A letter waiting for an Elf doesn't hold a slot |
| `additional_metadata` | `{case_ref, source}` | Desk deep links, run filtering |

**Built** (`letter_room/workflows/letter.py`). Differences from the first draft:
- No `concurrency` setting: the idempotency key already allows one run per letter.
- The parent's only own writes are **forward-only** status updates (`received → reading → awaiting_elf → granting → booked | refused`). A replay that runs `advance_status('reading')` again after the letter reached `granting` changes nothing and adds no duplicate event.
- A permanent tool failure (`NonRetryableError`, or retries used up) undoes the steps that returned a reference, newest first, each with its own key (`…:workshop:cancel:0`), then refuses kindly. Asking an Elf to retry is left out: the same keys would only replay the same rejection.
- A step whose response was never seen can't be undone, because we don't know its reference. With 12 retries, a lost response is always recovered by a replayed answer first.

Verified in `tests/hatchet/test_letter.py`: grant, refuse, Elf approves, Elf rejects, nobody answers (expires after reminder and escalation), and a 409 on the booking undone back to zero effects. Crashes are in the next section.

### Crash suite

Every test kills the worker straight after something commits, restarts it, and ends with the same check: the simulators' own effect records net out to the outcome (booked ⇒ n/n/n, refused ⇒ 0/0/0), exactly one `outcome.recorded` and one `reply.written` event, one frozen plan, and no tool call left `in_flight`.

| Kill point | How | Letter | Ends | Also checks |
|---|---|---|---|---|
| After the Stockroom, Workshop or Sleigh commits | sim fault `kill_worker_after_commit` | kite | booked 1/1/1 | that call is `abandoned → replayed` |
| After the Workshop commits an **undo** | sim fault at Workshop call 2, with a planted Sleigh 409 | kite | refused 0/0/0 | the cancel is `abandoned → replayed` |
| In the parent, before the first effect | failpoint `letter:before_effects` | kite | booked 1/1/1 | no service called twice |
| After the reading is saved | failpoint `read_letter:after_save` | kite | booked 1/1/1 | two readings, the plan is the first one's |
| After the outcome is recorded | failpoint `finalize:after_outcome` | kite | booked 1/1/1 | the confirmation still goes |
| After the reply is saved | failpoint `write_reply:after_save` | dragon | refused 0/0/0 | the first reply stands |
| While waiting for an Elf, who answers while no worker runs | `worker.stop()` | 2 drums | booked 2/2/2 | |
| The same, and **hatchet-lite is stopped too** (opt-in, `-m engine`) | `docker compose stop` | 2 drums | booked 2/2/2 | the decision waited in the outbox |

**Failpoints** (`letter_room/failpoints.py`): `crash_here(name)` does nothing unless the worker has `FAILPOINT_FILE` set. A test writes a name into that file; the first worker to reach that point deletes it and SIGKILLs itself, so it fires once and the replay runs through. DECISIONS 24.

**Chaos loop** (`tests/hatchet/test_chaos.py`, opt-in): eight letters (grants, refusals, two for an Elf) arrive over a few seconds into two supervised workers, every simulator call takes 0.3–1.5s, and a seeded killer SIGKILLs a random worker every 2–6s (`CHAOS_SEED`, `CHAOS_KILLS`, default 6; the seed is printed). An approver thread answers Elves and the sweeper runs every 10s. It fails if any letter breaks the invariants above, or if no kill landed on work in progress (counted from letters that took 20s+, abandoned tool calls and re-reads), so a run that only killed idle workers can't pass. Runs with seeds 7, 99, 31337 and 462650 (6–12 kills) all passed, with 1–3 of the 8 letters interrupted mid-run each time.

```bash
pytest -m crash                        # all crash tests plus the chaos loop (~6 min)
CHAOS_SEED=7 CHAOS_KILLS=12 pytest -m chaos
pytest -m engine                       # restarts hatchet-lite: stops a running dev stack's engine too
```

Plain `pytest` runs the crash tests but leaves out the chaos loop and the engine restart.

### `read_letter` (LLM)

```python
class ReadLetterInput(BaseModel):
    case_ref: str
    child_name: str
    body: str
    prompt_version: str
    catalog: list[CatalogItem]              # sku, name

class ReadLetterOutput(BaseModel):
    reading_id: int
    items: list[WishItem]                   # sku | None, asked_for, qty
    category: Category
    grantable: bool
    confidence: float
    refusal_reason: str | None
    reasoning_summary: str
    needs_elf_because: str | None
```
Settings: `retries=3`, backoff ×2 (max 20s), timeout 60s. Spawned with `child_key=f"read:{case_ref}"`.

**Built:** the task reads the letter, runs `decide()` and freezes the plan **in the same transaction as the reading**, then returns the frozen plan (`ReadLetterOutput{reading_id, plan}`). So the plan the parent branches on is a recorded child result, and the parent never reads the database to decide anything. A re-run (a retry, or a child killed mid-flight) stores a second reading for the desk's history but gets back the first plan. The reader is picked by `LLM_MODE`: `fake` (rule-based, `letter_room/agent/fake.py`), or Claude (`letter_room/agent/claude_reader.py`) in `live`, `record` or `replay`. Claude answers with structured output against a schema built from the catalog (`sku` is an enum of real SKUs or null). A missing cassette or a 4xx from the API is a `NonRetryableError`; 429s, 5xx and malformed or cut-off answers are retried. A model that declines to read a letter produces a `concerning` reading, so an Elf reads it.

### Approval ladder: `open_approval`, `close_approval` + waits in the parent

```python
class OpenApprovalInput(BaseModel):
    case_ref: str
    reason_code: str
    question: str
    proposed_action: dict
    context: dict                           # what the Elf will see

class ApprovalHandle(BaseModel):
    approval_id: UUID
    created_at: datetime                    # used for consider_events_since
    remind_at: datetime
    escalate_at: datetime
    due_at: datetime

class ElfDecision(BaseModel):               # event `elf:decision`, scope = case_ref
    approval_id: UUID
    case_ref: str
    decision: Literal["approve", "reject"]
    decided_by: str
    note: str | None

class CloseApprovalInput(BaseModel):
    approval_id: UUID
    reason: Literal["reminder", "escalate", "expire"]

class CloseApprovalOutput(BaseModel):
    status: Literal["open", "approved", "rejected", "expired"]
    decided_by: str | None
```

How the ladder runs:
1. `open_approval` inserts the row, or returns the existing open one. Its output is recorded, so the timestamps are stable across replays.
2. The parent waits on `or_(UserEventCondition("elf:decision", expression="input.approval_id == '<id>'", scope=case_ref, consider_events_since=created_at), SleepCondition(until remind_at))`.
3. On the event, the payload is authoritative. `approvals.decide()` queues it in the outbox, in the same transaction as its conditional `UPDATE … WHERE status='open'`, and only when that update won.
4. On a sleep wake, `close_approval(reason=...)` runs as a child, so its answer is recorded. It bumps the escalation level or, at `due_at`, expires the approval, and returns the **final** status. That covers an Elf deciding at the very moment of expiry.
5. When an approval expires, the letter is **refused** with a kind "we need a little more time" reply, and nothing is built.
6. Each rung's sleep is computed from the recorded handle (`remind_at - created_at`, …), never from `now()`, so a replay registers the same waits. Each wait has an explicit `signal_key` (`approval:<id>:<rung>`).
7. If the `elf:decision` push were lost anyway (the outbox makes that unlikely), the letter still learns the answer at its next rung, because `close_approval` returns the approval's real status.

Defaults: remind at 2h, Head Elf at 8h, expire at 24h (`APPROVAL_REMIND_AFTER_S`, `APPROVAL_ESCALATE_AFTER_S`, `APPROVAL_DEADLINE_S`). Tests use 3s / 6s / 9s.

`open_approval` returns the letter's existing approval **whatever its status**. If the worker dies after inserting it and an Elf answers before the retry, the retry finds the answered approval and the wait sees the earlier event (scope + `consider_events_since`).

### `write_reply` (LLM)

```python
class WriteReplyInput(BaseModel):
    case_ref: str
    child_name: str
    body: str
    kind: Literal["refusal", "need_more_time", "confirmation"]
    why: Literal["policy", "elf_declined", "no_answer", "workshop_failed", "booked"]

class WriteReplyOutput(BaseModel):
    kind: str
    body: str
    prompt_version: str | None
```
Settings: `retries=3`, timeout 60s. Writes `app.replies` only if no reply exists yet. Spawned with `child_key=f"reply:{case_ref}"`.

**Built:** the parent sends a fixed `why` code, never internal error text. The task loads the facts itself (the reading that froze the plan, the planned toys' catalog names) and picks the writer:

1. A `concerning` letter gets a fixed, hand-written reply (`fixed-concerning-v1`) in every mode. The model never writes to a child who may need help.
2. `LLM_MODE=fake` uses the templates in `letter_room/agent/replies.py`.
3. Otherwise Claude writes it (`reply-v1`, English), and `check_reply()` must pass: the child's name is there; no links or SKUs; 15–250 words; a refusal has no promise phrases ("on the sleigh", "you will get", "next year", …) and names no catalog toy except the one wished for; a confirmation names only booked toys.

A reply never changes an outcome, so it never fails the letter. A broken rule, a model that declines, or a missing cassette stores the template instead (`reply-v1/template-v1`), and `reply.written` records why in `fallback`. Transient API errors are retried, and fall back on the last attempt.

A booked letter's confirmation is written after `finalize_letter`, once the Sleigh has committed, so it never promises what didn't happen. If it fails, the letter stays booked.

### Tool tasks: `stockroom_reserve`, `workshop_build`, `sleigh_book`, plus `stockroom_release`, `workshop_cancel`, `sleigh_cancel`

```python
class ToolCallInput(BaseModel):
    case_ref: str
    line_no: int
    sku: str
    qty: int
    idem_key: str                           # "{case_ref}:{service}:{op}:{line_no}"
    upstream_ref: str | None                # reservation id → build, build id → book

class ToolCallOutput(BaseModel):
    external_ref: str
    replayed: bool                          # the simulator returned its stored answer
    call_no: int
```

| Task | retries | backoff | timeout | Extra |
|---|---|---|---|---|
| `stockroom_reserve` | 12 | ×2, max 30s | 15s | |
| `workshop_build` | 12 | ×2, max 30s | 45s | survives `slow` (client timeout 30s) |
| `sleigh_book` | 12 | ×2, max 60s | 15s | `RateLimit(static_key="sleigh-bookings", units=1)`; `rate_limits.put("sleigh-bookings", 6, duration="MINUTE")` |
| compensations | 12 | ×2, max 30s | 15s | their own keys, e.g. `…:stockroom:release:0` |

Retry budgets include worker crashes (spike 4). Every task is spawned with `child_key=idem_key`.

Implementation: `letter_room/workflows/toolcall.py` (`run_tool_call`, no Hatchet client, unit-testable) and `tools.py` (the six task declarations). Each attempt is recorded in `app.tool_calls` and `app.steps`:
- An attempt left `in_flight` by a dead worker becomes `abandoned` when the next attempt starts.
- A `timeout` followed by a `replayed` success is relabelled `lost_response`.

Verified end to end in `tests/hatchet/test_tool_tasks.py` with real Hatchet, simulator processes and a worker subprocess, in a throwaway Hatchet namespace. `RetryAfterError` works on `hatchet-lite`.

| Simulator response | Raised as |
|---|---|
| 5xx, client timeout, connection dropped | plain exception → retry with backoff |
| 429 | `RetryAfterError(after=Retry-After)` |
| 409 out of stock / key reused with a different payload | `NonRetryableError` → the parent compensates and asks an Elf |
| kill-worker marker | the process SIGKILLs itself → reassigned about 28s later (spike 4) |

The rate limit value comes from `SLEIGH_BOOKINGS_PER_MINUTE=6` and is shared by the simulator and Hatchet.

### `stuck_sweeper` (cron, every 5 min)

- **Input:** none.
- **Output:** `SweepResult {checked, restarted: list[str], gave_up: list[str]}`.
- **What it does:** looks at letters with no outcome that haven't changed for 5 minutes (`SWEEP_QUIET_S`). A letter whose run is `QUEUED` or `RUNNING` is left alone (waiting for an Elf or retrying a slow Workshop is not stuck), and so is one whose trigger is still in the outbox. Otherwise (`FAILED`, `CANCELLED`, `COMPLETED` without an outcome, or no run) it queues a new trigger through the outbox (`trigger_run:<ref>:restart:<n>`). After 3 restarts (`SWEEP_MAX_RESTARTS`) it marks the letter `stuck` for an Elf instead.
- **Why a restart is safe:** the new run reads the same frozen plan, calls the simulators with the same idempotency keys, and the outcome is write-once. `StatusBasedIdempotencyConfig` accepts a new trigger once the old run is terminal, and refuses one while it is live.
- **Built:** rules in `letter_room/sweeper.py` (no Hatchet import, tested against the database), cron wrapper in `letter_room/workflows/sweeper.py`. `tests/hatchet/test_intake_and_sweeper.py` cancels a letter mid-build, sweeps, and checks it books exactly once on a new run.

## Getting letters in, and running the pack

- **Intake:** `letters.submit_letter()` stores the letter and its `trigger_run:<case_ref>` outbox row in one transaction. Submitting twice queues one run.
- **Dispatcher:** claims due rows with `FOR UPDATE SKIP LOCKED`, sends each, marks it sent, and stores the run id on the letter. A failed send backs off (1s, 2s, 4s… up to 5 min). A trigger that collides with a live run counts as sent.
- **Dev stack** (`python -m letter_room.devstack`): three simulators, two letter workers under a supervisor that restarts a dead one, the dispatcher, the desk API and, with `--web`, the desk. `make up` starts it after Docker and the Hatchet token. `python -m letter_room.cli` submits letters, lists them, shows a timeline, answers approvals and arms faults.
- **Pack runner** (`scripts/run_pack.py`): its own database (`letterroom_pack`) and a fresh Hatchet namespace per run, so reruns never meet old runs. It resets the app and the simulators, loads the fault schedule, submits every letter, approves every approval as `pack-runner`, waits for every outcome, checks every fault fired, exports the logs and runs `digest.py`.

## Not used, and why

| Feature | Decision |
|---|---|
| DAG workflows with `wait_for` / `skip_if` | Rejected: branches and the approval loop read better as code in a durable parent |
| `ctx.put_stream` | Deprecated in 2.1. The desk gets updates from `app.events` (LISTEN/NOTIFY → SSE). `hatchet.streams` might be used later to stream the model's reasoning text live. |
| Embedded engine (`Hatchet.from_embedded`) | Rejected for now: downloads a binary on first use. `hatchet-lite` is the predictable choice for crash tests. |
| `DynamicDag` | Not needed |
