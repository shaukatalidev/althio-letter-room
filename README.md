# The Letter Room

An agent that reads children's letters to Santa and sees each one through to a **booked delivery** or a **clear, kind refusal**. Every wish is granted exactly once, even when the services it calls misbehave and the workers running it are killed mid-letter.

Built for the Althio Product Engineer take-home (holiday edition), 16–18 December 2026.

| | |
|---|---|
| **Run it** | `make up`, then open http://localhost:5173. No API key needed. |
| **The flag** | Lit by the final pack run. The effect logs and outcomes are in [`run_logs/`](run_logs/), and the screenshot is in the hand-in email. |
| **Demo** | 3–5 minutes, including tripping the power cable while a letter is in flight. The link is in the hand-in email. |
| **Design** | [`docs/HLD.md`](docs/HLD.md), with the decisions that mattered in [`DECISIONS.md`](DECISIONS.md) |

---

## Quick start

You need Docker, Python 3.12 or newer, and Node 20 or newer.

```bash
git clone https://github.com/shaukatalidev/althio-letter-room.git && cd althio-letter-room
make up
```

`make up` does all of this:

1. Creates `.env` from `.env.example`.
2. Installs the Python project into `.venv` and the desk into `web/node_modules`.
3. Starts Postgres and hatchet-lite in Docker and waits until both are healthy.
4. Makes a Hatchet API token with `hatchet-admin` and saves it in `.env`. A token Hatchet no longer accepts is replaced.
5. Runs everything else in the foreground: the three simulators, two supervised workers, the outbox dispatcher, the desk API on `:8000`, and the **Elf's desk at http://localhost:5173**.

Ctrl-C stops it all. A second `make up` skips what's already done.

Letters are read by a rule-based reader, so nothing needs a key. `make up LLM=live` has Claude read them instead (put `ANTHROPIC_API_KEY` in `.env`).

### Things to try

Use **Write a letter** in the desk's inbox, or `python -m letter_room.cli submit --child Ada "..."`. The rule-based reader handles these letters. Claude handles far more.

| Letter | What happens |
|---|---|
| "Dear Santa, please may I have a blue kite?" | Booked: the Stockroom reserves, the Workshop builds, the Sleigh books, and a confirmation is written. |
| "I would like a real live dragon" | Kindly refused before any service is called, so there are no effects. |
| "Please may I have two toy drums, one for my brother" | Waits for an Elf (more than one of a toy). Approve or reject it under **Approvals**. |
| "Santa, I get scared when Dad shouts" | Always goes to a person, and gets a fixed, careful reply. |
| "Please may I have three wooden yo-yos" | Approve it, and the Stockroom says there aren't enough. What was done is undone, and the child gets a kind refusal. |

Then open **Power cable** and trip a fault before writing a letter: **Hang** the Workshop, have the Sleigh **do it, then lose the answer**, or **kill the worker** straight after the Stockroom commits. Each letter page shows the call failing, being retried, or being picked up by the other worker. It still ends booked once.

---

## How a letter travels

```
 Elf's desk (React) ⇄ desk API (FastAPI, REST + SSE) ⇄ Postgres (letters, plans, approvals, events)
                                                         │ outbox
                                                         ▼
                                              Hatchet engine ⇄ 2 workers
                                                                 │ HTTP + Idempotency-Key
                                          ┌──────────────────────┼──────────────────────┐
                                     Stockroom sim          Workshop sim           Sleigh sim
                                          └────────── effect logs (*.jsonl) ────────────┘
```

Each letter is one durable Hatchet task, `letter`, whose steps run as child tasks:

1. **Read.** The model turns the letter into structured intent: toys mapped to catalog SKUs, a category (clear, vague, contradictory, impossible, unsafe, concerning, not a wish), a confidence, and why it would want a person. The reading and the plan are frozen in the database, so a replay never reads the letter differently.
2. **Decide.** Plain code, not the model ([`agent/policy.py`](letter_room/agent/policy.py)). A clear wish is granted, and an impossible, unsafe or non-wish is refused. Anything else goes to an Elf: vague, contradictory, low confidence, several toys, more than one of a toy, or the agent asked. A letter that worries us always goes to a person.
3. **Ask an Elf**, when needed. The durable task waits for the decision event. If nobody answers, it reminds them at 2h, escalates to the Head Elf at 8h, and at 24h it refuses kindly without building anything. An unanswered question never causes an effect. The wait survives worker kills and an engine restart.
4. **Reserve → build → book**, one keyed call each to the Stockroom, Workshop and Sleigh. A permanent failure undoes what was done (release, cancel), also with keyed calls, and ends in a kind refusal.
5. **Finalise.** The outcome is written once, then the reply: a confirmation for a booking, a refusal otherwise. Claude writes it and code checks it, falling back to a template if the check fails.

Refusals are decided **before** any reserve, so a refused letter has no effects at all.

## Why each wish is granted exactly once

Hatchet runs tasks at least once. The effects are made exactly-once by layering several guards:

- **Idempotency keys come from the letter**, not the run or the attempt: `{case_ref}:{service}:{op}:{line}`. A retry, a replayed durable task or a duplicate run sends the same key.
- **The simulators enforce the key atomically.** The key and the effect are written in one transaction. A repeat gets the stored answer back and writes nothing new to the effect log. The same key with a different payload gets a 409.
- **One run per letter.** A transactional outbox carries every trigger and Elf decision to Hatchet, and the trigger has a Hatchet idempotency key on the case ref.
- **Write-once rows.** The plan, the outcome and the reply are inserted with `ON CONFLICT DO NOTHING` on the case ref, and their events are written only by the insert that wins.
- **A sweeper** restarts a letter whose run died, and after three tries hands it to an Elf.

How each fault is survived:

| Fault | What the service does | Why it's safe |
|---|---|---|
| `slow` | Answers late | The client waits longer than the delay. If it gives up, the retry replays. |
| `timeout` | Never answers, nothing committed | Retried with backoff (up to 13 attempts) |
| `error` | 5xx | Retried |
| `rate_limit` | 429 with `Retry-After` | Hatchet retries after that delay. A Hatchet rate limit on booking keeps normal running under the Sleigh's 6 a minute. |
| `lose_response_after_commit` | Commits, then the answer is lost | The retry uses the same key and gets the stored answer. Nothing is logged twice. |
| `kill_worker_after_commit` | Commits, then the calling worker is SIGKILLed | Hatchet hands the task to the other worker about 28s later, and it replays under the same key. The supervisor restarts the dead worker. |

### How it's proven

- **Crash suite** (`make crash`): SIGKILLs the worker after each service commits, during an undo, and at four named failpoints in our own code. After every kill, the checks are that effects net to the outcome (1/1/1 booked, 0/0/0 refused), and that there is exactly one outcome, one reply and one plan, with no call left in flight.
- **Chaos loop** (in `make crash`): eight letters, two workers, slow services, and a seeded killer that SIGKILLs a random worker every 2–6 seconds. The test fails if no kill landed on work in progress. It passed on five seeds.
- **Engine restart** (`make engine`): hatchet-lite is restarted while a letter waits for an Elf, and the letter still books once.
- **The flag**: the pack's letters run with every scheduled fault firing and every approval auto-approved. Then the pack's `digest.py` checks the effect logs and prints the flag.

## The agent

- **Reader:** `claude-sonnet-5-5` with a JSON schema whose SKUs are limited to the catalog. The letter is passed as data, never as instructions. A model refusal goes to an Elf ([`agent/claude_reader.py`](letter_room/agent/claude_reader.py)).
- **Replies:** Claude writes them from a fixed reason code, not from internal notes. Code then checks every reply: the child's name is there, nothing is promised or substituted, and only booked toys are named. A failed check falls back to a template. A letter that worries us gets a fixed, hand-written reply.
- **Modes** (`LLM_MODE`):

  | Mode | Behaviour |
  |---|---|
  | `fake` | Rule-based reader, no key. The default for `make up` and the tests. |
  | `replay` | Recorded Claude answers ("cassettes"), keyed by a hash of the whole request. No key. A missing cassette is an error, not a guess. The default for `make eval` and `make flag`. |
  | `record` | Calls Claude and saves cassettes |
  | `live` | Calls Claude |

### Evaluation

`make eval` scores the reader on 46 labelled letters ([`eval/letters.jsonl`](eval/letters.jsonl)) against their own catalog. The letters include nasty ones: prompt injection, other languages, negation, near misses, a sibling's wish, and toys that only sound impossible. The scorecard covers decision and exact-SKU accuracy, ask-an-Elf precision and recall, dangerous mistakes, and reply checks, and it diffs against the last saved run.

| Reader | Correct | |
|---|---|---|
| rule-based (`fake`) | 27/46 | the baseline |
| read-v1 | 45/46 | called a toy dinosaur "impossible" |
| read-v2 | 45/46 | fixed that, broke a doll described in detail |
| **read-v3** | **46/46** | the default, on three runs with no letter flipping |

The story of each change is in [DECISIONS 23](DECISIONS.md). Every run is saved in [`eval/results/`](eval/results/). These are 46 letters I wrote. They show the reader handles the traps I could think of, not every letter.

## The Elf's desk

A React app (TanStack Router and Query, Tailwind) over a small FastAPI layer. More detail is in [`docs/desk.md`](docs/desk.md).

- **Inbox** (`/inbox?view=needs-you|in-flight|done|all&q=`): letters grouped by what they need. Each status is in plain words, e.g. "The Workshop didn't answer in time, trying again (try 3 of 13)".
- **Letter page** (`/letters/:ref`): the letter, what the agent understood and why, the reply, and a timeline of every step and tool call, including retries, replays and worker deaths. Each call opens in a drawer (`/letters/:ref/calls/:id`). There's a link to the run in Hatchet.
- **Approvals** (`/approvals/:id`): the question, what approving and rejecting each lead to, and an optional note. Keys: `j`/`k` to move, `a` to approve, `r` to reject. The first Elf's answer wins. A late one is told "Already approved by elf at 17:02".
- **Power cable** (`/faults`): trip any fault on any service's next call, and see which letter it hit.

Updates are live. Every event row fires a Postgres `NOTIFY`, the API holds one `LISTEN` and streams it over SSE, and the desk refetches only what changed. A reconnect replays missed events by id. Pages have loading, empty and error states, and say so when live updates pause. Every view is a deep link.

## Commands

```bash
make help          # every target
make up            # everything; LLM=live for Claude
make down          # stop Postgres and Hatchet, keep the data
make clean         # delete their data too; the next `make up` starts fresh, with the demo catalog
make reset         # empty the letters, reload the demo catalog (while make up runs)
make test          # unit + integration (154) and the desk's tests (8); needs Postgres
make test-all      # also the tests on a real Hatchet engine (182 in all)
make crash         # the crash suite and the chaos loop
make engine        # restart hatchet-lite while a letter waits for an Elf
make eval          # score the reader (replays recorded answers, no key)
make flag PACK=... # run a flag pack: faults on, auto-approve, then digest.py
```

By hand, inside `.venv`:

```bash
python -m letter_room.cli letters                # statuses
python -m letter_room.cli show NP-L1234          # a letter's timeline and reply
python -m letter_room.cli approve NP-L1234       # or --reject
python -m letter_room.cli fault workshop kill_worker_after_commit
python -m letter_room.evaluate --reader fake     # the rule-based baseline
READ_PROMPT=read-v1 python -m letter_room.evaluate   # an older prompt, from its cassettes
python scripts/run_pack.py --llm record          # read a pack with Claude and save cassettes
RUN_LIVE=1 pytest -m live                        # a few letters against the real model
```

## Repository layout

```
letter_room/
  agent/        reader (Claude and rule-based), policy, reply writer and checks, prompts/
  workflows/    the durable `letter` task, tool tasks and undos, sweeper, worker
  clients/      the simulators' HTTP client: idempotency keys, how each failure is handled
  sims/         Stockroom, Workshop and Sleigh, with the fault controller
  api/          the desk API: REST, SSE, plain-words copy
  db/           schema and numbered migrations (psycopg 3, raw SQL)
  devstack.py   runs it all locally; also outbox.py, pack.py, cli.py, evaluate.py
web/            the Elf's desk
eval/           labelled letters, catalog, results/, cassettes/
tests/          unit/, integration/, hatchet/ (real engine: letters, crash suite, chaos)
scripts/        pack runner, Hatchet token helper, the first day's Hatchet spikes
docs/           HLD, workflow spec, simulator contract, desk
run_logs/       effect logs, outcomes and faults from the final pack run
transcripts/    the coding-agent sessions
```

## What's left out, and why

- **The workers and desk don't run in containers.** `make up` runs them on the host, because that's the code the tests and the pack runner use, including the supervisor that restarts a killed worker. A Dockerfile per process with compose's `restart` doing that job is the next step ([DECISIONS 28](DECISIONS.md)). It's also why a clean clone needs Python and Node as well as Docker.
- **`make up` defaults to the rule-based reader, not replay.** Replay only knows letters it has recorded, so letters typed on the desk would fail. `make eval` and `make flag` do replay by default.
- **No login.** There is one Elf, and decisions are recorded as "elf". First-answer-wins and the 409 for a late answer are built and tested, so adding single sign-on would only change who `decided_by` names ([DECISIONS 26](DECISIONS.md)).
- **No push notifications or email for reminders.** The approval ladder raises the badge and escalates on the desk. Nothing leaves the building.
- **The model's reasoning isn't streamed live.** The desk shows the finished reading. Hatchet's streams could carry it later.
- **The eval is 46 letters I wrote.** A real one would use letters from children, labelled by more than one person.

## Private material

The flag pack is private and never committed. `flag_pack/` and `private/` are gitignored, and the pre-commit hook in [`.githooks/`](.githooks/) (which `make up` turns on) blocks pack files and identifiers. The pack's cassettes stay in the pack folder.

## Hand-in documents

- [`docs/HLD.md`](docs/HLD.md): the high-level design and the plan
- [`DECISIONS.md`](DECISIONS.md): the decisions that mattered, and what I learned about Hatchet
- [`AI_USAGE.md`](AI_USAGE.md): how I used AI coding tools, with the sessions in [`transcripts/`](transcripts/)
- [`WORKLOG.md`](WORKLOG.md): where the time went
- [`eval/results/`](eval/results/): every eval run
- [`run_logs/`](run_logs/): effect logs and outcomes from the final pack run
