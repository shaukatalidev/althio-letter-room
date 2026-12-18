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

The target is **one documented command from a clean clone**, with a mode that needs no model API key:

```bash
cp .env.example .env
make up            # docker compose: hatchet-lite, postgres, sims, worker, api, web  (LLM_MODE=replay)
make test          # unit + integration
make crash         # crash tests: SIGKILL workers mid-run, assert exactly-once
make eval          # run the labelled letter set and print a scorecard
make flag PACK=... # run a flag pack with faults on, auto-approve, then digest
```

These commands are being built. This section will be updated as each one lands. What works today:

```bash
docker compose up -d                       # Postgres + hatchet-lite
# put a Hatchet API token in .env as HATCHET_CLIENT_TOKEN (from the Hatchet UI, :8888)
python -m letter_room.devstack             # 3 simulators, 2 supervised workers, outbox dispatcher, desk API (:8000)
cd web && npm install && npm run dev       # the Elf's desk: http://localhost:5173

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
python -m letter_room.evaluate             # score the reader on 46 labelled letters (replay, no key)
python -m letter_room.evaluate --reader fake      # the rule-based baseline
READ_PROMPT=read-v1 python -m letter_room.evaluate   # an older prompt, from its cassettes
pytest                                     # unit, integration, and Hatchet tests
pytest -m crash                            # kill workers mid-letter + a seeded chaos loop
pytest -m engine                           # also restart hatchet-lite while a letter waits
RUN_LIVE=1 pytest -m live                  # a few letters against the real model
```

### LLM modes

| `LLM_MODE` | Behaviour |
|---|---|
| `replay` | Recorded model responses from `eval/cassettes/` (the pack's: `flag_pack/cassettes/`). No API key needed. A letter with no cassette fails rather than guessing. |
| `record` | Calls Claude (`LLM_MODEL`, default `claude-sonnet-5-5`) and saves each response as a cassette |
| `live` | Calls Claude, records nothing |
| `fake` | Rule-based reader, no key, no cassettes. The dev stack and the tests use it by default. |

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
