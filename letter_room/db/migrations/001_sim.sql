-- Simulator schema: Stockroom, Workshop and Sleigh.
-- The simulators are the only writers here, and the app never reads this schema.
-- `effects` is the source of truth for what was committed. The *.jsonl effect
-- logs are exported from it.

CREATE SCHEMA IF NOT EXISTS sim;

-- ---------------------------------------------------------------------------
-- Call counting
-- ---------------------------------------------------------------------------

-- One row per service. Bumped in its own short transaction at the start of
-- every business request, so a slow call never holds the lock.
CREATE TABLE sim.call_counters (
    service text PRIMARY KEY CHECK (service IN ('stockroom', 'workshop', 'sleigh')),
    calls   bigint NOT NULL DEFAULT 0 CHECK (calls >= 0)
);

INSERT INTO sim.call_counters (service) VALUES ('stockroom'), ('workshop'), ('sleigh');

-- One row per counted request: what the service saw, for debugging and the desk.
-- Inserted with the counter bump. `result` is filled in when the call ends.
CREATE TABLE sim.calls (
    service     text   NOT NULL REFERENCES sim.call_counters (service),
    call_no     bigint NOT NULL CHECK (call_no > 0),
    endpoint    text   NOT NULL,
    idem_key    text,
    case_ref    text,
    result      text CHECK (result IN ('ok', 'replayed', 'conflict', 'invalid', 'failed')),
    fault_id    text,
    http_status int,
    latency_ms  int,
    received_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    PRIMARY KEY (service, call_no)
);

CREATE INDEX calls_case_ref_idx ON sim.calls (case_ref) WHERE case_ref IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Effects and idempotency
-- ---------------------------------------------------------------------------

-- Committed effects only, in digest.py's line format plus provenance.
-- Each key has at most one effect: the last line of defence against doing a thing twice.
CREATE TABLE sim.effects (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service      text   NOT NULL REFERENCES sim.call_counters (service),
    op           text   NOT NULL,
    case_ref     text   NOT NULL,
    sku          text   NOT NULL,
    qty          int    NOT NULL CHECK (qty > 0),
    idem_key     text   NOT NULL,
    call_no      bigint NOT NULL,
    committed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (service, idem_key),
    CHECK (
        (service = 'stockroom' AND op IN ('reserve', 'release'))
        OR (service = 'workshop' AND op IN ('build', 'cancel'))
        OR (service = 'sleigh' AND op IN ('book', 'cancel'))
    )
);

CREATE INDEX effects_case_ref_idx ON sim.effects (case_ref);

-- The stored answer for each key. A replay with the same key and payload gets
-- this response back unchanged. The same key with a different payload is a 409.
-- Business rejections (e.g. out of stock) are stored too, so a replay gets the
-- same answer. Pre-commit faults are never stored.
CREATE TABLE sim.idempotency (
    service         text   NOT NULL REFERENCES sim.call_counters (service),
    idem_key        text   NOT NULL,
    request_hash    text   NOT NULL,
    response_status int    NOT NULL,
    response_body   jsonb  NOT NULL,
    effect_id       bigint REFERENCES sim.effects (id),
    call_no         bigint NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (service, idem_key)
);

-- ---------------------------------------------------------------------------
-- Faults
-- ---------------------------------------------------------------------------

-- The schedule (from a fault schedule file) and manual triggers (the demo's
-- power-cable panel) live together. Each fault fires at most once.
-- faults.jsonl is exported from the rows that fired.
CREATE TABLE sim.faults (
    id             text PRIMARY KEY,
    service        text NOT NULL REFERENCES sim.call_counters (service),
    fault          text NOT NULL CHECK (fault IN (
                       'slow', 'error', 'timeout', 'rate_limit',
                       'lose_response_after_commit', 'kill_worker_after_commit')),
    trigger        text NOT NULL CHECK (trigger IN ('at_call', 'next_call')),
    call_no        bigint CHECK (call_no > 0),
    params         jsonb NOT NULL DEFAULT '{}',
    source         text NOT NULL CHECK (source IN ('schedule', 'manual')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    fired_at       timestamptz,
    fired_call_no  bigint,
    fired_case_ref text,
    CHECK ((trigger = 'at_call') = (call_no IS NOT NULL)),
    CHECK ((fired_at IS NULL) = (fired_call_no IS NULL))
);

CREATE UNIQUE INDEX faults_at_call_uq ON sim.faults (service, call_no) WHERE trigger = 'at_call';
CREATE INDEX faults_armed_next_idx ON sim.faults (service, created_at)
    WHERE trigger = 'next_call' AND fired_at IS NULL;

-- ---------------------------------------------------------------------------
-- Domain: Stockroom
-- ---------------------------------------------------------------------------

CREATE TABLE sim.inventory (
    sku         text PRIMARY KEY,
    name        text NOT NULL,
    stock_total int  NOT NULL CHECK (stock_total >= 0),
    reserved    int  NOT NULL DEFAULT 0,
    CHECK (reserved BETWEEN 0 AND stock_total)
);

CREATE TABLE sim.reservations (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_ref         text NOT NULL,
    sku              text NOT NULL REFERENCES sim.inventory (sku),
    qty              int  NOT NULL CHECK (qty > 0),
    status           text NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved', 'released')),
    idem_key         text NOT NULL UNIQUE,
    release_idem_key text UNIQUE,
    created_at       timestamptz NOT NULL DEFAULT now(),
    released_at      timestamptz,
    CHECK ((status = 'released') = (released_at IS NOT NULL))
);

CREATE INDEX reservations_case_ref_idx ON sim.reservations (case_ref);

-- ---------------------------------------------------------------------------
-- Domain: Workshop
-- ---------------------------------------------------------------------------

-- The services don't validate each other: reservation_ref is recorded, not enforced.
CREATE TABLE sim.builds (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_ref        text NOT NULL,
    sku             text NOT NULL,
    qty             int  NOT NULL CHECK (qty > 0),
    reservation_ref text,
    status          text NOT NULL DEFAULT 'built' CHECK (status IN ('built', 'cancelled')),
    idem_key        text NOT NULL UNIQUE,
    cancel_idem_key text UNIQUE,
    created_at      timestamptz NOT NULL DEFAULT now(),
    cancelled_at    timestamptz,
    CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL))
);

CREATE INDEX builds_case_ref_idx ON sim.builds (case_ref);

-- ---------------------------------------------------------------------------
-- Domain: Sleigh
-- ---------------------------------------------------------------------------

CREATE TABLE sim.bookings (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_ref        text NOT NULL,
    sku             text NOT NULL,
    qty             int  NOT NULL CHECK (qty > 0),
    build_ref       text,
    status          text NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled')),
    idem_key        text NOT NULL UNIQUE,
    cancel_idem_key text UNIQUE,
    created_at      timestamptz NOT NULL DEFAULT now(),
    cancelled_at    timestamptz,
    CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL))
);

CREATE INDEX bookings_case_ref_idx ON sim.bookings (case_ref);
