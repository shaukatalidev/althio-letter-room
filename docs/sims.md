# Simulators: contract

Three HTTP services built from one app (`letter_room/sims/app.py`, picked by `SERVICE`):

| Service | Port | Business endpoints |
|---|---|---|
| Stockroom | 8101 | `POST /reserve`, `POST /release`, `GET /stock` |
| Workshop | 8102 | `POST /build`, `POST /cancel` |
| Sleigh | 8103 | `POST /book`, `POST /cancel` |

They are meant to behave like real third-party services: they commit what they commit, and they misbehave when told to.

## Requests

Every business `POST` needs an `Idempotency-Key` header. The worker always sends `{case_ref}:{service}:{op}:{line_no}`.

| Endpoint | Body |
|---|---|
| `POST /reserve` | `{case_ref, sku, qty}` |
| `POST /release` | `{case_ref, reservation_id}` |
| `POST /build` | `{case_ref, sku, qty, reservation_ref?}` |
| `POST /cancel` (workshop) | `{case_ref, build_id}` |
| `POST /book` | `{case_ref, sku, qty, build_ref?}` |
| `POST /cancel` (sleigh) | `{case_ref, booking_id}` |
| `GET /stock` | none |

`qty` defaults to 1 and must be at least 1.

## Responses

Success:
```json
{ "result": { "reservation_id": "res_17", "case_ref": "NP-0001", "sku": "KITE", "qty": 1, "status": "reserved" },
  "call_no": 42, "replayed": false }
```
`replayed: true` means "you already did this, here is the original answer". No new effect happened.

Error:
```json
{ "error": { "code": "out_of_stock", "message": "Only 0 left of KITE.", "retryable": false }, "call_no": 43 }
```

| HTTP | `code` | Retryable | Meaning |
|---|---|---|---|
| 400 | `missing_idempotency_key` | no | Client bug |
| 422 | `invalid_request` | no | Body failed validation |
| 404 | `unknown_sku` / `not_found` | no | Stored for the key; a replay gets the same answer |
| 409 | `out_of_stock` | no | Stored for the key |
| 409 | `idempotency_conflict` | no | Same key, different body |
| 429 | `rate_limited` | yes | `Retry-After` header in seconds |
| 500 | `internal_error` | yes | Nothing was committed |
| 504 | `timeout` | yes | Nothing was committed, **unless** the response was lost after commit (see below) |

## What happens on every request

1. **Count it.** A short transaction bumps `sim.call_counters`, records the call in `sim.calls`, and claims any fault for this call (`at_call` = this call number, otherwise the oldest armed `next_call`). Every business request counts: replays, invalid requests, `GET /stock`. `/healthz` and `/admin/*` don't.
2. **Pre-commit faults** (nothing is committed):

   | Fault | Behaviour |
   |---|---|
   | `slow` | sleeps `delay_s` (default `SIM_SLOW_S`=4s), then carries on normally and commits |
   | `error` | `500 internal_error` |
   | `rate_limit` | `429` with `Retry-After: SIM_RETRY_AFTER_S` (default 1) |
   | `timeout` | hangs `SIM_HANG_S` (default 45s, longer than any client timeout), then `504` |

3. **Validate** the key and body.
4. **Commit or replay,** in one transaction. A known key returns its stored response (`replayed: true`), or a 409 if the body differs. A new key applies the business rule, writes the effect row and the stored response together. Two concurrent requests with the same key: one wins, the other is served the winner's answer.
5. **Post-commit faults** (the effect *is* committed):

   | Fault | Behaviour |
   |---|---|
   | `lose_response_after_commit` | hangs `SIM_HANG_S`, then `504`. To the client it looks exactly like a timeout. |
   | `kill_worker_after_commit` | normal response plus the header `X-Sim-Fault: kill_worker`. The worker's client SIGKILLs its own process before using the response. |

A fault that lands on a replay still fires and is logged, but there is nothing new to commit.

## Normal behaviour (no faults)

- **Sleigh:** at most `SLEIGH_BOOKINGS_PER_MINUTE` (6) new bookings in any 60s window. Beyond that it returns `429` with `Retry-After` set to when a slot frees. Replays of an existing booking are not limited.
- **Base latency:** each service sleeps a random `SIM_BASE_LATENCY_MS` (e.g. `100-400`) before answering, so a slow Stockroom is visible on the desk. It's `0` in tests.
- **Domain rules:**
  - A release or cancel of something already released or cancelled succeeds without a new effect.
  - Release and cancel check that the item belongs to the `case_ref` (`404` otherwise).
  - The services don't validate each other; `reservation_ref` and `build_ref` are recorded only.

## Admin (not counted)

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Liveness |
| `POST /admin/reset` | `{catalog: [{sku, name, stock}], faults: [{id, service, call, fault, params?}]}`: wipes this service's state, zeroes its counter, seeds the catalog (Stockroom only) and loads the faults addressed to this service |
| `POST /admin/faults` | `{fault, params?}`: arms a one-off fault on the **next** call (the power-cable panel) |
| `GET /admin/faults` | Scheduled and manual faults, and which have fired |
| `GET /admin/calls?case_ref=&limit=` | The calls this service saw |

## Logs

`python -m letter_room.sims.export --out run_logs/` writes `stockroom.jsonl`, `workshop.jsonl`, `sleigh.jsonl` (`{"op","case_ref","sku","qty"}` per committed effect, in commit order) and `faults.jsonl` (`{"id"}` per fired fault) from the database.

## The worker's client (`letter_room/clients/sims.py`)

| What the client sees | Raised as | What Hatchet does |
|---|---|---|
| 2xx | returns `ToolResult(data, call_no, replayed, latency_ms)` | done |
| 2xx + `X-Sim-Fault: kill_worker` | process SIGKILLs itself | reassigns the task (~28s); the retry replays |
| no response within the client timeout | `SimTimeout` | retry |
| connection refused / reset | `SimUnavailable` | retry |
| 5xx | `SimUnavailable` | retry |
| 429 | `SimRateLimited(retry_after)` | `RetryAfterError` |
| other 4xx | `SimRejected(code)` | `NonRetryableError` |

Client timeouts (`SIM_TIMEOUT_<SERVICE>_S`): Stockroom 8s, Workshop 30s, Sleigh 8s. These are longer than `SIM_SLOW_S`, shorter than `SIM_HANG_S`, and shorter than each Hatchet task's `execution_timeout`.
