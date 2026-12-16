-- App schema: letters, the agent's reading and plan, workflow progress, Elf
-- approvals and outcomes. Written by the worker and the API. Never reads `sim`.

CREATE SCHEMA IF NOT EXISTS app;

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

CREATE FUNCTION app.touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$;

CREATE FUNCTION app.forbid_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% on %.% is not allowed: rows are frozen once written',
        TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = 'integrity_constraint_violation';
END $$;

-- ---------------------------------------------------------------------------
-- Catalog: the app's own copy, seeded from the catalog file. Plan items must
-- name a real SKU, so the database rejects any SKU the model invents.
-- ---------------------------------------------------------------------------

CREATE TABLE app.catalog (
    sku  text PRIMARY KEY,
    name text NOT NULL
);

-- ---------------------------------------------------------------------------
-- Letters
-- ---------------------------------------------------------------------------

CREATE TABLE app.letters (
    case_ref       text PRIMARY KEY,
    child_name     text NOT NULL,
    body           text NOT NULL,
    source         text NOT NULL DEFAULT 'api' CHECK (source IN ('pack', 'eval', 'manual', 'api')),
    status         text NOT NULL DEFAULT 'received' CHECK (status IN (
                       'received', 'reading', 'awaiting_elf', 'granting',
                       'booked', 'refused', 'stuck')),
    status_detail  text,       -- a line for the Elf: "Waiting on the Workshop, try 3 of 8"
    priority       smallint NOT NULL DEFAULT 0,
    hatchet_run_id text,
    received_at    timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX letters_inbox_idx ON app.letters (status, priority DESC, received_at);

CREATE TRIGGER letters_touch BEFORE UPDATE ON app.letters
    FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- ---------------------------------------------------------------------------
-- The agent's reading (one row per LLM attempt, history kept)
-- ---------------------------------------------------------------------------

CREATE TABLE app.readings (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_ref          text NOT NULL REFERENCES app.letters (case_ref),
    prompt_version    text NOT NULL,
    model             text NOT NULL,
    llm_mode          text NOT NULL CHECK (llm_mode IN ('live', 'record', 'replay', 'fake')),
    input_hash        text NOT NULL,
    output            jsonb NOT NULL,
    category          text NOT NULL CHECK (category IN (
                          'clear', 'vague', 'contradictory', 'impossible', 'unsafe',
                          'not_a_wish', 'concerning')),
    grantable         boolean NOT NULL,
    confidence        real NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    reasoning_summary text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX readings_case_ref_idx ON app.readings (case_ref, created_at DESC);

-- ---------------------------------------------------------------------------
-- The plan: FROZEN once written (first writer wins, no updates or deletes).
-- Idempotency keys are built from (case_ref, service, op, line_no), so a plan
-- that changed after a crash could produce new keys and grant a wish twice.
-- ---------------------------------------------------------------------------

CREATE TABLE app.plans (
    case_ref       text PRIMARY KEY REFERENCES app.letters (case_ref),
    reading_id     bigint NOT NULL REFERENCES app.readings (id),
    decision       text NOT NULL CHECK (decision IN ('grant', 'refuse', 'ask_elf')),
    policy_version text NOT NULL,
    policy_rules   jsonb NOT NULL DEFAULT '[]',  -- which rules fired and why
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.plan_items (
    case_ref  text     NOT NULL REFERENCES app.plans (case_ref),
    line_no   smallint NOT NULL CHECK (line_no >= 0),
    sku       text     NOT NULL REFERENCES app.catalog (sku),
    asked_for text     NOT NULL,
    qty       int      NOT NULL DEFAULT 1 CHECK (qty > 0),
    PRIMARY KEY (case_ref, line_no)
);

CREATE TRIGGER plans_frozen BEFORE UPDATE OR DELETE ON app.plans
    FOR EACH ROW EXECUTE FUNCTION app.forbid_change();
CREATE TRIGGER plan_items_frozen BEFORE UPDATE OR DELETE ON app.plan_items
    FOR EACH ROW EXECUTE FUNCTION app.forbid_change();

-- ---------------------------------------------------------------------------
-- Workflow progress: drives the letter page's timeline
-- ---------------------------------------------------------------------------

CREATE TABLE app.steps (
    case_ref     text     NOT NULL REFERENCES app.letters (case_ref),
    step         text     NOT NULL CHECK (step IN (
                     'read', 'decide', 'approval', 'reserve', 'build', 'book', 'finalize')),
    line_no      smallint NOT NULL DEFAULT 0,
    state        text     NOT NULL DEFAULT 'pending' CHECK (state IN (
                     'pending', 'running', 'retrying', 'waiting', 'done', 'failed', 'skipped')),
    attempts     int      NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    external_ref text,    -- reservation / build / booking id returned by the simulator
    last_error   text,
    detail       jsonb    NOT NULL DEFAULT '{}',
    started_at   timestamptz,
    finished_at  timestamptz,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (case_ref, step, line_no)
);

CREATE TRIGGER steps_touch BEFORE UPDATE ON app.steps
    FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- One row per attempt, so the desk can show slow, retrying and failed calls.
-- A call left 'in_flight' by a killed worker is marked 'abandoned' when the
-- next attempt with the same idem_key starts.
CREATE TABLE app.tool_calls (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_ref            text     NOT NULL REFERENCES app.letters (case_ref),
    step                text     NOT NULL,
    line_no             smallint NOT NULL DEFAULT 0,
    service             text     NOT NULL CHECK (service IN ('stockroom', 'workshop', 'sleigh')),
    op                  text     NOT NULL,
    idem_key            text     NOT NULL,
    attempt             int      NOT NULL CHECK (attempt > 0),
    hatchet_task_run_id text,
    state               text     NOT NULL DEFAULT 'in_flight' CHECK (state IN (
                            'in_flight', 'ok', 'replayed', 'error', 'timeout',
                            'rate_limited', 'lost_response', 'abandoned')),
    http_status         int,
    error_code          text,
    error_message       text,
    started_at          timestamptz NOT NULL DEFAULT now(),
    finished_at         timestamptz,
    latency_ms          int,
    next_retry_at       timestamptz,
    FOREIGN KEY (case_ref, step, line_no) REFERENCES app.steps (case_ref, step, line_no)
);

CREATE INDEX tool_calls_case_idx ON app.tool_calls (case_ref, started_at);
CREATE INDEX tool_calls_in_flight_idx ON app.tool_calls (idem_key) WHERE state = 'in_flight';

-- ---------------------------------------------------------------------------
-- Elf approvals
-- ---------------------------------------------------------------------------

CREATE TABLE app.approvals (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    case_ref         text NOT NULL REFERENCES app.letters (case_ref),
    reason_code      text NOT NULL,
    question         text NOT NULL,
    proposed_action  jsonb NOT NULL,
    context          jsonb NOT NULL,      -- snapshot of exactly what the Elf saw
    status           text NOT NULL DEFAULT 'open' CHECK (status IN (
                         'open', 'approved', 'rejected', 'expired', 'cancelled')),
    decided_by       text,
    decided_at       timestamptz,
    note             text,
    remind_at        timestamptz NOT NULL,
    escalate_at      timestamptz NOT NULL,
    due_at           timestamptz NOT NULL,
    escalation_level smallint NOT NULL DEFAULT 0 CHECK (escalation_level >= 0),
    created_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'open') = (decided_at IS NULL)),
    CHECK (status NOT IN ('approved', 'rejected') OR decided_by IS NOT NULL),
    CHECK (remind_at <= escalate_at AND escalate_at <= due_at)
);

-- At most one open question per letter.
CREATE UNIQUE INDEX approvals_one_open_uq ON app.approvals (case_ref) WHERE status = 'open';
CREATE INDEX approvals_queue_idx ON app.approvals (due_at) WHERE status = 'open';

-- ---------------------------------------------------------------------------
-- Replies to the child and final outcomes
-- ---------------------------------------------------------------------------

CREATE TABLE app.replies (
    case_ref       text PRIMARY KEY REFERENCES app.letters (case_ref),
    kind           text NOT NULL CHECK (kind IN ('refusal', 'confirmation', 'need_more_time')),
    body           text NOT NULL,
    prompt_version text,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- Write-once: insert with ON CONFLICT DO NOTHING. outcomes.jsonl is exported from here.
CREATE TABLE app.outcomes (
    case_ref    text PRIMARY KEY REFERENCES app.letters (case_ref),
    outcome     text NOT NULL CHECK (outcome IN ('booked', 'refused')),
    sku         text,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CHECK (outcome = 'booked' OR sku IS NULL)
);

CREATE TRIGGER outcomes_frozen BEFORE UPDATE OR DELETE ON app.outcomes
    FOR EACH ROW EXECUTE FUNCTION app.forbid_change();

-- ---------------------------------------------------------------------------
-- Activity feed + realtime: each insert notifies the API, which fans out over SSE
-- ---------------------------------------------------------------------------

CREATE TABLE app.events (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_ref   text REFERENCES app.letters (case_ref),
    type       text NOT NULL,
    actor      text NOT NULL,             -- 'agent' | 'worker' | 'system' | 'elf:<name>'
    payload    jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX events_case_idx ON app.events (case_ref, id);

CREATE FUNCTION app.notify_event() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('letter_events', json_build_object(
        'id', NEW.id, 'case_ref', NEW.case_ref, 'type', NEW.type)::text);
    RETURN NEW;
END $$;

CREATE TRIGGER events_notify AFTER INSERT ON app.events
    FOR EACH ROW EXECUTE FUNCTION app.notify_event();

-- ---------------------------------------------------------------------------
-- Transactional outbox: a letter and its run trigger are committed together,
-- so a crash between ingest and trigger can't drop a wish.
-- ---------------------------------------------------------------------------

CREATE TABLE app.outbox (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL CHECK (kind IN ('trigger_run', 'push_event')),
    dedupe_key   text NOT NULL UNIQUE,    -- e.g. 'trigger_run:<case_ref>'
    payload      jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    available_at timestamptz NOT NULL DEFAULT now(),
    sent_at      timestamptz,
    attempts     int NOT NULL DEFAULT 0,
    last_error   text
);

CREATE INDEX outbox_pending_idx ON app.outbox (available_at) WHERE sent_at IS NULL;
