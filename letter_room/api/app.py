"""The Elf's desk API: REST for reading and deciding, SSE for live updates.

    uvicorn letter_room.api.app:app --port 8000

Reads go straight to the app schema (queries.py). The only writes are the ones an Elf
makes: a new letter (through the outbox, like any intake) and an approval decision
(approvals.decide: first Elf wins, the decision reaches Hatchet through the outbox).
Faults are passed through to the simulators. There is no login: every decision is
recorded as made by "elf" (DECISIONS.md).
"""

import asyncio
import base64
import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from letter_room import approvals as approvals_mod
from letter_room.api import queries
from letter_room.api.stream import HEARTBEAT_S, Broadcaster, sse
from letter_room.db.conn import database_url
from letter_room.letters import submit_letter
from letter_room.sims.config import SERVICES

ELF = "elf"
FAULTS = (
    "timeout",
    "error",
    "slow",
    "rate_limit",
    "lose_response_after_commit",
    "kill_worker_after_commit",
)
DEFAULT_SIM_PORTS = {"stockroom": 8101, "workshop": 8102, "sleigh": 8103}


def hatchet_run_url(run_id: str | None) -> str | None:
    """The run in the Hatchet dashboard. The tenant is the token's subject (a JWT)."""
    if not run_id:
        return None
    base = os.environ.get("HATCHET_URL", "http://localhost:8888")
    tenant = ""
    try:
        claims = os.environ.get("HATCHET_CLIENT_TOKEN", "").split(".")[1]
        tenant = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["sub"]
    except (IndexError, ValueError, KeyError):
        pass
    return f"{base}/workflow-runs/{run_id}" + (f"?tenant={tenant}" if tenant else "")


def sim_urls() -> dict[str, str]:
    return {
        s: os.environ.get(f"{s.upper()}_URL", f"http://localhost:{DEFAULT_SIM_PORTS[s]}")
        for s in SERVICES
    }


class NewLetter(BaseModel):
    child_name: str = Field(min_length=1, max_length=80)
    body: str = Field(min_length=1, max_length=5000)


class Decision(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = Field(None, max_length=500)


class ArmFault(BaseModel):
    service: Literal["stockroom", "workshop", "sleigh"]
    fault: Literal[FAULTS]  # type: ignore[valid-type]


def create_app(db_url: str | None = None) -> FastAPI:
    db_url = db_url or database_url()
    pool = ConnectionPool(
        db_url, kwargs={"row_factory": dict_row, "autocommit": True}, min_size=1, open=False
    )
    broadcaster = Broadcaster(db_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        pool.open()
        broadcaster.start()
        yield
        await broadcaster.stop()
        pool.close()

    app = FastAPI(title="The Letter Room: Elf's desk API", lifespan=lifespan)
    app.state.broadcaster = broadcaster
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.environ.get("DESK_ORIGINS", "http://localhost:5173").split(","),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # --- letters ----------------------------------------------------------------------

    @app.get("/api/letters")
    def list_letters(
        view: Literal["needs-you", "in-flight", "done", "all"] = "needs-you",
        q: str | None = Query(None, max_length=100),
    ) -> dict:
        with pool.connection() as conn:
            return queries.letters(conn, view, q.strip() if q else None)

    @app.get("/api/letters/{case_ref}")
    def get_letter(case_ref: str) -> dict:
        with pool.connection() as conn:
            row = queries.letter(conn, case_ref)
        if row is None:
            raise HTTPException(404, f"No letter {case_ref}")
        return {**row, "hatchet_run_url": hatchet_run_url(row["hatchet_run_id"])}

    @app.get("/api/letters/{case_ref}/calls/{call_id}")
    def get_call(case_ref: str, call_id: int) -> dict:
        with pool.connection() as conn:
            row = queries.tool_call(conn, case_ref, call_id)
        if row is None:
            raise HTTPException(404, f"No call {call_id} on {case_ref}")
        return row

    @app.post("/api/letters", status_code=201)
    def new_letter(body: NewLetter) -> dict:
        ref = f"NP-D{uuid.uuid4().hex[:6].upper()}"
        with pool.connection() as conn:
            submit_letter(conn, ref, body.child_name.strip(), body.body.strip(), "manual")
        return {"case_ref": ref}

    # --- approvals --------------------------------------------------------------------

    @app.get("/api/approvals")
    def list_approvals(status: Literal["open", "all"] = "open") -> dict:
        with pool.connection() as conn:
            return {"approvals": queries.approvals(conn, status)}

    @app.get("/api/approvals/{approval_id}")
    def get_approval(approval_id: uuid.UUID) -> dict:
        with pool.connection() as conn:
            row = queries.approval(conn, str(approval_id))
        if row is None:
            raise HTTPException(404, "No such approval")
        return row

    @app.post("/api/approvals/{approval_id}/decision")
    def decide(approval_id: uuid.UUID, body: Decision) -> dict:
        with pool.connection() as conn:
            try:
                result = approvals_mod.decide(
                    conn, str(approval_id), body.decision, ELF, body.note or None
                )
            except LookupError:
                raise HTTPException(404, "No such approval") from None
        if not result.won:
            # Someone else answered first, or it ran out of time. Say who and when.
            raise HTTPException(
                409,
                {
                    "message": _already(result),
                    "status": result.status,
                    "decided_by": result.decided_by,
                    "decided_at": result.decided_at,
                },
            )
        return {"status": result.status, "decided_at": result.decided_at}

    # --- faults (the "power cable" panel) ---------------------------------------------

    @app.get("/api/faults")
    async def list_faults() -> dict:
        async with httpx.AsyncClient(timeout=3) as client:

            async def one(service: str, url: str) -> dict:
                try:
                    r = await client.get(url + "/admin/faults")
                    r.raise_for_status()
                    return {"service": service, "up": True, "faults": r.json()["faults"]}
                except httpx.HTTPError:
                    return {"service": service, "up": False, "faults": []}

            services = await asyncio.gather(*(one(s, u) for s, u in sim_urls().items()))
        return {"services": services, "kinds": FAULTS}

    @app.post("/api/faults", status_code=201)
    async def arm_fault(body: ArmFault) -> dict:
        url = sim_urls()[body.service]
        async with httpx.AsyncClient(timeout=3) as client:
            try:
                r = await client.post(url + "/admin/faults", json={"fault": body.fault})
                r.raise_for_status()
            except httpx.HTTPError as e:
                raise HTTPException(502, f"The {body.service} simulator didn't answer") from e
        return r.json()

    # --- health and live updates ------------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict:
        async with httpx.AsyncClient(timeout=2) as client:

            async def up(url: str) -> bool:
                try:
                    return (await client.get(url)).status_code == 200
                except httpx.HTTPError:
                    return False

            hatchet = os.environ.get("HATCHET_URL", "http://localhost:8888")
            checks = await asyncio.gather(
                up(hatchet + "/api/ready"), *(up(u + "/healthz") for u in sim_urls().values())
            )
        try:
            with pool.connection(timeout=2) as conn:
                conn.execute("SELECT 1")
            db = True
        except Exception:  # noqa: BLE001
            db = False
        return {
            "database": db,
            "live_updates": broadcaster.connected.is_set(),
            "hatchet": checks[0],
            "simulators": dict(zip(SERVICES, checks[1:], strict=True)),
            "hatchet_url": hatchet,
        }

    @app.get("/api/stream")
    async def stream(request: Request) -> StreamingResponse:
        last = request.headers.get("last-event-id") or request.query_params.get("after")
        last_id = int(last) if last and last.isdigit() else None

        async def events():
            with broadcaster.subscribe() as q:  # subscribe first, then catch up: no gap
                yield "retry: 3000\n\n"
                sent = last_id or 0
                if last_id is not None:
                    with pool.connection() as conn:
                        missed = queries.events_after(conn, last_id)
                    for m in missed:
                        sent = m["id"]
                        yield sse(m)
                else:
                    with pool.connection() as conn:
                        row = conn.execute("SELECT max(id) AS id FROM app.events").fetchone()
                    sent = row["id"] or 0
                    yield sse({"type": "hello", "id": sent})
                while True:
                    try:
                        m = await asyncio.wait_for(q.get(), timeout=HEARTBEAT_S)
                    except TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": ping\n\n"
                        continue
                    if m.get("id"):
                        if m["id"] <= sent:
                            continue  # already sent while catching up
                        sent = m["id"]
                    yield sse(m)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


def _already(result) -> str:
    """The desk adds the time in the Elf's own timezone from `decided_at`."""
    if result.status in ("approved", "rejected"):
        return f"Already {result.status} by {result.decided_by}"
    if result.status == "expired":
        return "Too late: nobody answered in time, so the child was sent a kind note"
    return f"This question is {result.status} now"


app = create_app()
