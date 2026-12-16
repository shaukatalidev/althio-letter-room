"""One simulator app, three services. Run with:

    SERVICE=stockroom uvicorn letter_room.sims.app:app --port 8101

See docs/sims.md for the contract.
"""

import asyncio
import hashlib
import json
import random
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection, errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field, ValidationError

from letter_room.sims.config import SimConfig
from letter_room.sims.domain import OPERATIONS, Operation, Outcome

PRE_COMMIT = {"slow", "error", "rate_limit", "timeout"}
KILL_HEADER = "X-Sim-Fault"


@dataclass
class Fault:
    id: str
    fault: str
    params: dict


class BookingWindow:
    """The Sleigh's own limit: at most N new bookings in any 60s window (in memory)."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self.accepted: deque[float] = deque()

    def retry_after(self) -> int | None:
        now = time.monotonic()
        while self.accepted and now - self.accepted[0] >= 60:
            self.accepted.popleft()
        if len(self.accepted) < self.per_minute:
            return None
        return max(1, int(60 - (now - self.accepted[0])) + 1)

    def record(self) -> None:
        self.accepted.append(time.monotonic())


def error_body(code: str, message: str, retryable: bool, call_no: int | None) -> dict:
    return {"error": {"code": code, "message": message, "retryable": retryable}, "call_no": call_no}


def _request_hash(path: str, body: dict) -> str:
    return hashlib.sha256((path + json.dumps(body, sort_keys=True)).encode()).hexdigest()


# --- per-call bookkeeping -----------------------------------------------------


async def begin_call(
    conn: AsyncConnection, service: str, endpoint: str, idem_key: str | None, case_ref: str | None
) -> tuple[int, Fault | None]:
    """Count the call and claim its fault, in one short transaction."""
    async with conn.transaction():
        call_no = (
            await (
                await conn.execute(
                    """UPDATE sim.call_counters SET calls = calls + 1
                       WHERE service = %s RETURNING calls""",
                    (service,),
                )
            ).fetchone()
        )["calls"]
        fault = await (
            await conn.execute(
                """UPDATE sim.faults SET fired_at = now(), fired_call_no = %(n)s,
                          fired_case_ref = %(ref)s
                   WHERE id = (
                       SELECT id FROM sim.faults
                       WHERE service = %(s)s AND fired_at IS NULL
                         AND ((trigger = 'at_call' AND call_no = %(n)s) OR trigger = 'next_call')
                       ORDER BY (trigger = 'at_call') DESC, created_at
                       LIMIT 1 FOR UPDATE SKIP LOCKED)
                   RETURNING id, fault, params""",
                {"s": service, "n": call_no, "ref": case_ref},
            )
        ).fetchone()
        await conn.execute(
            """INSERT INTO sim.calls (service, call_no, endpoint, idem_key, case_ref, fault_id)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (service, call_no, endpoint, idem_key, case_ref, fault and fault["id"]),
        )
    return call_no, Fault(**fault) if fault else None


async def finish_call(
    conn: AsyncConnection, service: str, call_no: int, result: str, status: int, started: float
) -> None:
    await conn.execute(
        """UPDATE sim.calls SET result = %s, http_status = %s, latency_ms = %s, finished_at = now()
           WHERE service = %s AND call_no = %s""",
        (result, status, int((time.monotonic() - started) * 1000), service, call_no),
    )


async def commit_or_replay(
    conn: AsyncConnection,
    service: str,
    op: Operation,
    req: BaseModel,
    idem_key: str,
    req_hash: str,
    call_no: int,
    window: BookingWindow | None,
) -> tuple[Outcome, bool]:
    """Returns (outcome, replayed). Effect, stored response and domain change commit together."""
    for _ in range(3):
        try:
            async with conn.transaction():
                stored = await (
                    await conn.execute(
                        """SELECT request_hash, response_status, response_body FROM sim.idempotency
                           WHERE service = %s AND idem_key = %s""",
                        (service, idem_key),
                    )
                ).fetchone()
                if stored:
                    if stored["request_hash"] != req_hash:
                        return Outcome(
                            409,
                            {
                                "error": {
                                    "code": "idempotency_conflict",
                                    "message": "This key was already used for a different request.",
                                    "retryable": False,
                                }
                            },
                        ), False
                    return Outcome(stored["response_status"], stored["response_body"]), True

                if window is not None and window.retry_after() is not None:
                    return Outcome(
                        429,
                        {
                            "error": {
                                "code": "rate_limited",
                                "message": "The Sleigh office is fully booked this minute.",
                                "retryable": True,
                            }
                        },
                        effect=None,
                    ), False

                outcome = await op.handler(conn, req, idem_key)
                effect_id = None
                if outcome.effect:
                    e = outcome.effect
                    effect_id = (
                        await (
                            await conn.execute(
                                """INSERT INTO sim.effects
                                       (service, op, case_ref, sku, qty, idem_key, call_no)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                                (service, e.op, e.case_ref, e.sku, e.qty, idem_key, call_no),
                            )
                        ).fetchone()
                    )["id"]
                await conn.execute(
                    """INSERT INTO sim.idempotency (service, idem_key, request_hash,
                           response_status, response_body, effect_id, call_no)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (
                        service,
                        idem_key,
                        req_hash,
                        outcome.status,
                        Jsonb(outcome.body),
                        effect_id,
                        call_no,
                    ),
                )
            if window is not None and outcome.effect:
                window.record()
            return outcome, False
        except errors.UniqueViolation:
            continue  # a concurrent request with the same key won; read its answer
    raise RuntimeError(f"could not settle idempotency key {idem_key}")


# --- app ----------------------------------------------------------------------


class ResetBody(BaseModel):
    catalog: list[dict] = Field(default_factory=list)  # {sku, name, stock}
    faults: list[dict] = Field(default_factory=list)  # {id, service, call, fault, params?}


class ArmFault(BaseModel):
    fault: str
    params: dict = Field(default_factory=dict)


def create_app(config: SimConfig) -> FastAPI:
    service = config.service
    pool = AsyncConnectionPool(
        config.database_url,
        kwargs={"row_factory": dict_row, "autocommit": True},
        min_size=1,
        max_size=10,
        open=False,
    )
    window = BookingWindow(config.bookings_per_minute) if service == "sleigh" else None

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await pool.open()
        yield
        await pool.close()

    app = FastAPI(title=f"{service} simulator", lifespan=lifespan)
    app.state.config = config
    app.state.pool = pool

    async def handle(request: Request, op: Operation | None) -> JSONResponse:
        started = time.monotonic()
        raw = await request.body()
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = None
        idem_key = request.headers.get("Idempotency-Key")
        case_ref = body.get("case_ref") if isinstance(body, dict) else None

        async with pool.connection() as conn:
            call_no, fault = await begin_call(conn, service, request.url.path, idem_key, case_ref)

        async def done(result: str, status: int, content: dict, headers=None) -> JSONResponse:
            async with pool.connection() as conn:
                await finish_call(conn, service, call_no, result, status, started)
            return JSONResponse({**content, "call_no": call_no}, status, headers=headers)

        if config.base_latency_s[1] > 0:
            await asyncio.sleep(random.uniform(*config.base_latency_s))

        # Pre-commit faults: nothing is committed.
        if fault and fault.fault in PRE_COMMIT:
            if fault.fault == "slow":
                await asyncio.sleep(float(fault.params.get("delay_s", config.slow_s)))
            elif fault.fault == "error":
                return await done(
                    "failed",
                    500,
                    error_body("internal_error", "Something broke on our side.", True, None),
                )
            elif fault.fault == "rate_limit":
                return await done(
                    "failed",
                    429,
                    error_body("rate_limited", "Too many requests, slow down.", True, None),
                    headers={"Retry-After": str(config.retry_after_s)},
                )
            elif fault.fault == "timeout":
                await asyncio.sleep(float(fault.params.get("hang_s", config.hang_s)))
                return await done(
                    "failed", 504, error_body("timeout", "No answer in time.", True, None)
                )

        if op is None:  # GET /stock
            async with pool.connection() as conn:
                rows = await (
                    await conn.execute(
                        """SELECT sku, name, stock_total - reserved AS available
                           FROM sim.inventory ORDER BY sku"""
                    )
                ).fetchall()
            return await done("ok", 200, {"result": {"items": rows}, "replayed": False})

        if not idem_key:
            return await done(
                "invalid",
                400,
                error_body(
                    "missing_idempotency_key", "Send an Idempotency-Key header.", False, None
                ),
            )
        try:
            req = op.request.model_validate(body)
        except ValidationError as e:
            return await done(
                "invalid",
                422,
                error_body("invalid_request", str(e.errors()[0]["msg"]), False, None),
            )

        async with pool.connection() as conn:
            outcome, replayed = await commit_or_replay(
                conn, service, op, req, idem_key, _request_hash(op.path, body), call_no, window
            )

        if outcome.status == 429:
            return await done(
                "failed",
                429,
                outcome.body,
                headers={"Retry-After": str(window.retry_after() if window else 1)},
            )
        result = (
            "replayed" if replayed else {409: "conflict", 404: "invalid"}.get(outcome.status, "ok")
        )

        # Post-commit faults: the effect is committed whatever the client sees.
        if fault and fault.fault == "lose_response_after_commit":
            await asyncio.sleep(float(fault.params.get("hang_s", config.hang_s)))
            return await done(result, 504, error_body("timeout", "No answer in time.", True, None))
        headers = (
            {KILL_HEADER: "kill_worker"}
            if fault and fault.fault == "kill_worker_after_commit"
            else None
        )
        return await done(result, outcome.status, {**outcome.body, "replayed": replayed}, headers)

    def endpoint_for(op: Operation):
        async def endpoint(request: Request) -> JSONResponse:
            return await handle(request, op)

        return endpoint

    for op in OPERATIONS[service]:
        app.add_api_route(op.path, endpoint_for(op), methods=["POST"], name=op.path.strip("/"))

    if service == "stockroom":

        @app.get("/stock")
        async def stock(request: Request) -> JSONResponse:
            return await handle(request, None)

    # --- admin (not counted) ----------------------------------------------------

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True, "service": service}

    @app.post("/admin/reset")
    async def reset(body: ResetBody) -> dict:
        async with pool.connection() as conn, conn.transaction():
            await reset_service(conn, service, body.catalog, body.faults)
        return {"ok": True, "service": service}

    @app.post("/admin/faults")
    async def arm(body: ArmFault) -> dict:
        async with pool.connection() as conn:
            n = (
                await (
                    await conn.execute(
                        "SELECT count(*) AS n FROM sim.faults WHERE service = %s AND source = 'manual'",
                        (service,),
                    )
                ).fetchone()
            )["n"]
            fid = f"m-{service}-{n + 1}"
            await conn.execute(
                """INSERT INTO sim.faults (id, service, fault, trigger, params, source)
                   VALUES (%s, %s, %s, 'next_call', %s, 'manual')""",
                (fid, service, body.fault, Jsonb(body.params)),
            )
        return {"id": fid, "fault": body.fault, "armed": "next_call"}

    @app.get("/admin/faults")
    async def list_faults() -> dict:
        async with pool.connection() as conn:
            rows = await (
                await conn.execute(
                    """SELECT id, fault, trigger, call_no, source, fired_at, fired_call_no,
                              fired_case_ref
                       FROM sim.faults WHERE service = %s ORDER BY created_at, id""",
                    (service,),
                )
            ).fetchall()
        return {"faults": rows}

    @app.get("/admin/calls")
    async def list_calls(case_ref: str | None = None, limit: int = 100) -> dict:
        async with pool.connection() as conn:
            rows = await (
                await conn.execute(
                    """SELECT call_no, endpoint, idem_key, case_ref, result, fault_id, http_status,
                              latency_ms, received_at
                       FROM sim.calls
                       WHERE service = %s AND (%s::text IS NULL OR case_ref = %s)
                       ORDER BY call_no DESC LIMIT %s""",
                    (service, case_ref, case_ref, limit),
                )
            ).fetchall()
        return {"calls": rows}

    return app


async def reset_service(
    conn: AsyncConnection, service: str, catalog: list[dict], faults: list[dict]
) -> None:
    """Wipe one service's state and reseed it. Each service owns its own rows."""
    await conn.execute("DELETE FROM sim.idempotency WHERE service = %s", (service,))
    await conn.execute("DELETE FROM sim.effects WHERE service = %s", (service,))
    await conn.execute("DELETE FROM sim.calls WHERE service = %s", (service,))
    await conn.execute("DELETE FROM sim.faults WHERE service = %s", (service,))
    await conn.execute("UPDATE sim.call_counters SET calls = 0 WHERE service = %s", (service,))
    if service == "stockroom":
        await conn.execute("DELETE FROM sim.reservations")
        await conn.execute("DELETE FROM sim.inventory")
        for item in catalog:
            await conn.execute(
                "INSERT INTO sim.inventory (sku, name, stock_total) VALUES (%s, %s, %s)",
                (item["sku"], item["name"], item["stock"]),
            )
    elif service == "workshop":
        await conn.execute("DELETE FROM sim.builds")
    else:
        await conn.execute("DELETE FROM sim.bookings")
    for f in faults:
        if f["service"] != service:
            continue
        await conn.execute(
            """INSERT INTO sim.faults (id, service, fault, trigger, call_no, params, source)
               VALUES (%s, %s, %s, 'at_call', %s, %s, 'schedule')""",
            (f["id"], service, f["fault"], f["call"], Jsonb(f.get("params", {}))),
        )


def _app_from_env() -> FastAPI | None:
    import os

    return create_app(SimConfig.from_env()) if os.environ.get("SERVICE") else None


app = _app_from_env()
