# The Letter Room

An agent that reads children's letters to Santa and sees each one through to a **booked delivery** or a **clear, kind refusal**, with every wish granted exactly once. It keeps going when services misbehave and workers crash.

Built for the Althio Product Engineer take-home (holiday edition).

- **Agent:** a language model reads each letter, maps it to the catalog, and decides whether to grant it, refuse it or ask an Elf.
- **Tools:** three simulated services (Stockroom, Workshop, Sleigh). Each can misbehave on demand: slow, error, timeout, rate limit, response lost after commit, worker killed after commit.
- **Orchestration:** [Hatchet](https://hatchet.run): durable tasks, child tasks, event and timer waits, retries, rate limits, concurrency.
- **Exactly-once:** deterministic idempotency keys per letter and step, enforced atomically by the simulators. Proven with tests that kill workers mid-run.
- **Elf's desk:** a web app for the Elf on duty, with an inbox, a letter page (reasoning, steps, live tool-call state) and an approvals queue.

> **Status:** the letter workflow runs end to end with the rule-based reader (no API key), and the flag pack lights the star. The model reader, eval, and Elf's desk are next. See [`docs/HLD.md`](docs/HLD.md) for the design and the plan.

---

## Architecture (short version)

```
 Elf's desk (React) ⇄ API (FastAPI, REST + SSE) ⇄ App Postgres (read model, ledger, approvals)
                         │ trigger runs / push Elf decisions
                         ▼
                   Hatchet engine ⇄ Worker(s): letter workflow + tool tasks + LLM
                                          │ HTTP + Idempotency-Key
                         ┌────────────────┼────────────────┐
                     Stockroom sim    Workshop sim     Sleigh sim   → effect logs (*.jsonl)
```

The full design is in [`docs/HLD.md`](docs/HLD.md).

## Repository layout

```
letter_room/
  agent/        LLM letter reading, grant/refuse/ask policy, refusal letters, prompts/
  workflows/    Hatchet letter workflow (durable) and tool child tasks
  clients/      HTTP clients for the simulators (idempotency keys, fault handling)
  api/          FastAPI backend for the Elf's desk (REST + SSE, approvals → Hatchet events)
  sims/         Stockroom / Workshop / Sleigh simulators + fault controller
  db/           schema and migrations
web/            Elf's desk (React + TanStack Router/Query)
eval/           labelled letter set, eval runner, results/, recorded LLM cassettes/
tests/          unit/, integration/, hatchet/ (real engine, incl. crash tests and chaos)
scripts/        pack runner and dev helpers
transcripts/    exported coding-agent sessions
run_logs/       effect logs + flag from the final pack run
docs/           design docs
```

## Running it

You need Docker, Python 3.12 or newer, and Node 20 or newer. From a clean clone:

```bash
make up
```

That one command:

1. creates `.env` from `.env.example`;
2. installs the Python project into `.venv` and the desk into `web/node_modules`;
3. starts Postgres and hatchet-lite and waits until they are healthy;
4. makes a Hatchet API token with hatchet-admin and saves it in `.env`;
5. runs everything else in the foreground:
   - the three simulators;
   - two supervised workers;
   - the outbox dispatcher;
   - the desk API (`:8000`);
   - the Elf's desk at **http://localhost:5173**.

Ctrl-C stops it all. A second `make up` skips what's already done. Letters are read by the rule-based reader, so no API key is needed. `make up LLM=live` has Claude read them instead (put `ANTHROPIC_API_KEY` in `.env`).

```bash
make help          # every target
make down          # stop Postgres and Hatchet, keep the data
make clean         # delete their data too; the next `make up` starts empty
make reset         # empty the letters, load the demo catalog
make test          # unit + integration + the desk's tests (needs Postgres; make up or make infra)
make test-all      # also the tests on a real Hatchet engine
make crash         # SIGKILL workers mid-letter + a seeded chaos loop, assert exactly-once
make engine        # restart hatchet-lite while a letter waits for an Elf
make eval          # score the reader on 46 labelled letters (recorded answers, no key)
make flag PACK=... # run a flag pack with faults on, auto-approve, then digest
```

The same things by hand, and a few more (run inside `.venv`):

```bash
python -m letter_room.devstack --web       # what `make up` runs once Docker and the token are ready
python -m letter_room.cli reset            # empty state, demo catalog
python -m letter_room.cli submit --child Ada "Please may I have a blue kite"
python -m letter_room.cli letters          # statuses
python -m letter_room.cli show NP-L1234    # one letter's timeline and reply
python -m letter_room.cli approvals        # what's waiting for an Elf
python -m letter_room.cli approve NP-L1234 # or --reject
python -m letter_room.cli fault workshop kill_worker_after_commit   # next call misbehaves

python -m letter_room.agent.record eval/demo_letters.jsonl --replies   # read and reply with Claude, save cassettes
python scripts/run_pack.py --llm record    # first flag run: reads the pack with Claude (needs ANTHROPIC_API_KEY)
python scripts/run_pack.py                 # later flag runs: replays those readings, no key
python -m letter_room.evaluate --reader fake      # the rule-based baseline
READ_PROMPT=read-v1 python -m letter_room.evaluate   # an older prompt, from its cassettes
RUN_LIVE=1 pytest -m live                  # a few letters against the real model
```

### LLM modes

| `LLM_MODE` | Behaviour |
|---|---|
| `replay` | Recorded model responses from `eval/cassettes/` (the pack's: `flag_pack/cassettes/`). No API key needed. A letter with no cassette fails rather than guessing. |
| `record` | Calls Claude (`LLM_MODEL`, default `claude-sonnet-5-5`) and saves each response as a cassette |
| `live` | Calls Claude, records nothing |
| `fake` | Rule-based reader, no key, no cassettes. `make up`, the dev stack and the tests use it by default. |

## Private material

The flag pack provided for this task is private and is **never committed**. `flag_pack/` and `private/` are gitignored, and a pre-commit hook blocks pack files and their identifiers:

```bash
git config core.hooksPath .githooks
```

## Hand-in documents

- [`docs/HLD.md`](docs/HLD.md): high-level design
- [`DECISIONS.md`](DECISIONS.md): the decisions that mattered, including what I learned about Hatchet
- [`AI_USAGE.md`](AI_USAGE.md): how I used AI coding tools, with transcripts in [`transcripts/`](transcripts/)
- [`WORKLOG.md`](WORKLOG.md): where the time went
- Evaluation results: [`eval/results/`](eval/results/)

## What's left out and why

_To be filled in as the project takes shape._
