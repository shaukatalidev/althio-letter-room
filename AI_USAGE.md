# How I used AI coding tools

- **Tools:** Claude Code, for nearly all of the code, tests and docs. At runtime the letter
  reader and reply writer call `claude-sonnet-5-5`.

## What I delegated

Almost all of the writing. I described what I wanted and steered; Claude Code drafted and I
reviewed. That covers:

- **The design.** The HLD was mostly drafted by AI from my description of the brief. I
  steered it and asked for changes, and set the order of work: exactly-once and the flag
  first, then the agent, then the desk.
- **The code:** the schema and migrations, the three simulators, the Hatchet workflow and
  tool tasks, the outbox and sweeper, the Claude reader and reply writer, the eval harness,
  the crash suite, the desk API and React desk, and the Makefile.
- **The docs:** first drafts of README, DECISIONS and the docs/ pages.

I also used it heavily to learn. I asked it to explain each part back to me (the outbox, the
dispatcher, durable replay, the approval ladder, the tool-call error mapping, digest.py) until
I could explain them myself. I understand most of the system now and could change it. I can't
claim to have written or reviewed every line.

## What I checked, and how

I tried not to trust anything because it looked right, and asked for checks that can fail.

- **The flag, myself.** I ran the private pack and `digest.py`: 12 letters, all 8 scheduled
  faults fired (including two worker kills right after a simulator committed), 0 warnings,
  and check.html accepts the flag. The run was recorded against live Claude, then replayed
  from cassettes with no API key: same flag. `digest.py` is the grader's tool, not mine, so
  it's the check I lean on most.
- **The running app, myself.** I submitted letters through the CLI and the desk, and watched
  them in Hatchet's dashboard and the database: a booked letter, a kind refusal, a letter
  sent to an Elf, and a worker killed mid-letter that still ended with one build.
- **The code, myself.** I read diffs and files before committing, most closely the
  exactly-once path: idempotency keys, the simulators' commit-or-replay, the outbox, and the
  retry/give-up mapping.
- **Automated checks (written by the AI, results shown to me):** 191 tests against real
  Postgres and a real Hatchet engine; a crash suite that SIGKILLs the worker after each
  service commits, during an undo and at four failpoints, restarts the engine while a letter
  waits for an Elf, and runs a seeded chaos loop.
- **The model, by eval.** 46 labelled letters with a scorecard. The reader prompt went
  v1 45/46 → v2 (fixed that miss, broke another) → v3 46/46 on three runs. The eval also
  caught two false alarms in the reply check.
- **Guardrails.** Code, not the model, decides grant / refuse / ask an Elf, and every reply
  is checked in code (the child's name, no promises, only booked toys). A pre-commit hook
  blocks the private pack's ids, case refs and cassettes from the public repo.

## What I don't fully trust

- **Code I reviewed lightly:** mainly the React desk's edge states and styling, and some test
  helpers. I read the core path closely and the periphery less so.
- **The model on letters unlike my eval set.** 46/46 is on letters written for this project;
  real letters are messier. The safety net is that code decides and anything unclear goes to
  an Elf. The no-key fake reader is much weaker (27/46) and is only for running without a key.
- **Timing-dependent behaviour.** Worker reassignment after a kill takes about 28s, and the
  chaos and crash tests depend on timing. They pass here, but could be slower or flaky on
  another machine.
- **Hatchet behaviour** is what my spikes measured on this hatchet-lite version. A different
  version could change it.
- **Known rough edges I found while using it:** a devstack killed without a clean shutdown
  can leave simulator processes holding their ports, and throwaway test or pack namespaces
  leave the sweeper's cron behind, which piles up queued runs in the Hatchet dashboard.

Session transcripts are in [`transcripts/`](transcripts/), trimmed of anything private.
