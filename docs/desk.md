# The Elf's desk

A React app (`web/`) over a small FastAPI layer (`letter_room/api/`). It lets an Elf see what needs them, decide approvals, and watch letters travel through the Letter Room live.

```bash
make up    # everything, the desk at http://localhost:5173 (it proxies /api to :8000)
```

Without make: `python -m letter_room.devstack` for the simulators, workers, dispatcher and the API on :8000 (`--web` also serves the desk), or `cd web && npm run dev` for the desk on its own.

## Pages

| Route | What it's for |
|---|---|
| `/inbox?view=needs-you\|in-flight\|done\|all&q=` | Letters grouped by what they need. *Needs you* is questions and stuck letters; *On its way* is letters being read or made. Each row: the child, the wish in plain words, one status line ("The Workshop is slow today (11s), try 1 of 13"), and age. Rows that change get a brief wash. "Write a letter" sends one through the same intake as any other. |
| `/letters/$caseRef` | The letter on airmail paper; what the agent understood (kind of letter, how sure, each thing asked for and what it matched, why it asked an Elf, the decision and the rules behind it); the reply the child gets. On the right, the step timeline, each step with its tries as chips: *In flight*, *Slow (12s)*, *No answer, retrying, next in 8s*, *Replayed (no double)*, *Worker stopped; picked up again*, *Said no*. Undo steps appear when a grant is rolled back. A link opens the run in Hatchet. |
| `/letters/$caseRef/calls/$callId` | A drawer with every try under that idempotency key, why each ended as it did, and a plain explanation of why a retry can't do the work twice. |
| `/approvals`, `/approvals/$approvalId` | The queue, soonest deadline first, and a decision-first view: the letter, why the agent asked, what happens on approve and on reject, the deadline and whether a reminder or the Head Elf has gone out. Approve / Reject with an optional note. Keys: j/k, a, r. |
| `/faults` | The "power cable": trip any fault on a simulator's next call, see what's armed and what tripped on which letter. |

Every page has a loading skeleton, an empty state that says what to do, and an error state with *Try again*. A banner appears when live updates have been down for more than 3 seconds.

## API

| Endpoint | |
|---|---|
| `GET /api/letters?view=&q=` | Inbox rows and the count for each view |
| `GET /api/letters/{ref}` | The letter page in one call: readings (which one froze the plan), plan and items, steps with their tool calls, approvals, reply, outcome, events, Hatchet link |
| `GET /api/letters/{ref}/calls/{id}` | One call and every try under its key |
| `POST /api/letters` | Write a letter (`submit_letter`: stored and queued in one transaction) |
| `GET /api/approvals`, `GET /api/approvals/{id}` | Open questions; one question |
| `POST /api/approvals/{id}/decision` | `approvals.decide`: the first Elf wins. A later answer gets **409** with who decided and when |
| `GET /api/faults`, `POST /api/faults` | Passed through to the simulators' `/admin/faults` |
| `GET /api/health` | Database, live updates, Hatchet, each simulator |
| `GET /api/stream` | Server-sent events (below) |

Status wording lives in one place, `letter_room/api/copy.py`, so the web app never turns `rate_limited` into English itself.

## Live updates

Every `app.events` insert fires `pg_notify('letter_events', {id, case_ref, type})`. Tool calls, status changes, plans, approvals, replies and outcomes all write events. The API holds one `LISTEN` connection and fans each notice out to every browser over SSE.

- **Messages are small.** The browser refetches the queries a message touches (the inbox, that letter, the approval queue) instead of patching data. One copy of the data model, on the server. Bursts are batched into one refetch every 250ms.
- **Nothing is lost on a drop.** Each message carries the event id. The browser's `EventSource` sends `Last-Event-ID` when it reconnects, and the API replays the missed rows from `app.events` before going live again. It subscribes before it catches up, and drops duplicates by id, so there is no gap between the two.
- **Slow browsers** (1,000 messages behind) get a single `resync` and refetch everything.

## Tests

- `tests/integration/test_api.py`: inbox grouping and status wording, search, the letter page, first-Elf-wins with a 409, writing a letter queues its run, SSE live delivery and replay after `Last-Event-ID`.
- `tests/hatchet/test_desk.py`: a letter written through the API waits for an Elf, is approved through the API, and books 2/2/2 on the real engine.
- `web/src/test/`: which queries each live message refreshes, the call chips, time wording (`npm test`).
