"""Business rules for each simulator operation.

Each operation runs inside the commit transaction and returns an Outcome:
the response to store for the idempotency key, plus the effect to log (if any).
"""

from dataclasses import dataclass

from psycopg import AsyncConnection
from pydantic import BaseModel, Field


@dataclass
class Effect:
    op: str
    case_ref: str
    sku: str
    qty: int


@dataclass
class Outcome:
    status: int
    body: dict  # {"result": ...} or {"error": ...}
    effect: Effect | None = None


def ok(status: int, result: dict, effect: Effect | None = None) -> Outcome:
    return Outcome(status, {"result": result}, effect)


def rejected(status: int, code: str, message: str) -> Outcome:
    return Outcome(status, {"error": {"code": code, "message": message, "retryable": False}})


def _parse_id(ref: str, prefix: str) -> int | None:
    head, _, tail = ref.partition("_")
    return int(tail) if head == prefix and tail.isdigit() else None


# --- request bodies -----------------------------------------------------------


class ReserveRequest(BaseModel):
    case_ref: str = Field(min_length=1)
    sku: str = Field(min_length=1)
    qty: int = Field(1, ge=1)


class ReleaseRequest(BaseModel):
    case_ref: str = Field(min_length=1)
    reservation_id: str


class BuildRequest(BaseModel):
    case_ref: str = Field(min_length=1)
    sku: str = Field(min_length=1)
    qty: int = Field(1, ge=1)
    reservation_ref: str | None = None


class CancelBuildRequest(BaseModel):
    case_ref: str = Field(min_length=1)
    build_id: str


class BookRequest(BaseModel):
    case_ref: str = Field(min_length=1)
    sku: str = Field(min_length=1)
    qty: int = Field(1, ge=1)
    build_ref: str | None = None


class CancelBookingRequest(BaseModel):
    case_ref: str = Field(min_length=1)
    booking_id: str


# --- Stockroom ----------------------------------------------------------------


async def reserve(conn: AsyncConnection, req: ReserveRequest, idem_key: str) -> Outcome:
    taken = await (
        await conn.execute(
            """UPDATE sim.inventory SET reserved = reserved + %s
               WHERE sku = %s AND stock_total - reserved >= %s RETURNING sku""",
            (req.qty, req.sku, req.qty),
        )
    ).fetchone()
    if taken is None:
        item = await (
            await conn.execute(
                "SELECT stock_total - reserved AS available FROM sim.inventory WHERE sku = %s",
                (req.sku,),
            )
        ).fetchone()
        if item is None:
            return rejected(404, "unknown_sku", f"The Stockroom has never heard of {req.sku}.")
        return rejected(409, "out_of_stock", f"Only {item['available']} left of {req.sku}.")
    row = await (
        await conn.execute(
            """INSERT INTO sim.reservations (case_ref, sku, qty, idem_key)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (req.case_ref, req.sku, req.qty, idem_key),
        )
    ).fetchone()
    result = {
        "reservation_id": f"res_{row['id']}",
        "case_ref": req.case_ref,
        "sku": req.sku,
        "qty": req.qty,
        "status": "reserved",
    }
    return ok(201, result, Effect("reserve", req.case_ref, req.sku, req.qty))


async def release(conn: AsyncConnection, req: ReleaseRequest, idem_key: str) -> Outcome:
    rid = _parse_id(req.reservation_id, "res")
    row = await (
        await conn.execute(
            """SELECT id, sku, qty, status FROM sim.reservations
               WHERE id = %s AND case_ref = %s FOR UPDATE""",
            (rid, req.case_ref),
        )
    ).fetchone()
    if row is None:
        return rejected(
            404, "not_found", f"No reservation {req.reservation_id} for {req.case_ref}."
        )
    result = {"reservation_id": req.reservation_id, "case_ref": req.case_ref, "status": "released"}
    if row["status"] == "released":
        return ok(200, result)
    await conn.execute(
        """UPDATE sim.reservations SET status = 'released', released_at = now(),
               release_idem_key = %s WHERE id = %s""",
        (idem_key, row["id"]),
    )
    await conn.execute(
        "UPDATE sim.inventory SET reserved = reserved - %s WHERE sku = %s",
        (row["qty"], row["sku"]),
    )
    return ok(200, result, Effect("release", req.case_ref, row["sku"], row["qty"]))


# --- Workshop and Sleigh ------------------------------------------------------
# Same shape: create a record, or cancel one that belongs to the letter.


async def _create(conn, table, prefix, id_field, effect_op, req, ref_col, ref_val, idem_key):
    row = await (
        await conn.execute(
            f"""INSERT INTO sim.{table} (case_ref, sku, qty, {ref_col}, idem_key)
                VALUES (%s, %s, %s, %s, %s) RETURNING id, status""",
            (req.case_ref, req.sku, req.qty, ref_val, idem_key),
        )
    ).fetchone()
    result = {
        id_field: f"{prefix}_{row['id']}",
        "case_ref": req.case_ref,
        "sku": req.sku,
        "qty": req.qty,
        "status": row["status"],
    }
    return ok(201, result, Effect(effect_op, req.case_ref, req.sku, req.qty))


async def _cancel(conn, table, prefix, id_field, live_status, ref, case_ref, idem_key):
    rid = _parse_id(ref, prefix)
    row = await (
        await conn.execute(
            f"SELECT id, sku, qty, status FROM sim.{table} WHERE id = %s AND case_ref = %s FOR UPDATE",
            (rid, case_ref),
        )
    ).fetchone()
    if row is None:
        return rejected(
            404, "not_found", f"No {id_field.removesuffix('_id')} {ref} for {case_ref}."
        )
    result = {id_field: ref, "case_ref": case_ref, "status": "cancelled"}
    if row["status"] != live_status:
        return ok(200, result)
    await conn.execute(
        f"""UPDATE sim.{table} SET status = 'cancelled', cancelled_at = now(),
                cancel_idem_key = %s WHERE id = %s""",
        (idem_key, row["id"]),
    )
    return ok(200, result, Effect("cancel", case_ref, row["sku"], row["qty"]))


async def build(conn: AsyncConnection, req: BuildRequest, idem_key: str) -> Outcome:
    return await _create(
        conn,
        "builds",
        "bld",
        "build_id",
        "build",
        req,
        "reservation_ref",
        req.reservation_ref,
        idem_key,
    )


async def cancel_build(conn: AsyncConnection, req: CancelBuildRequest, idem_key: str) -> Outcome:
    return await _cancel(
        conn, "builds", "bld", "build_id", "built", req.build_id, req.case_ref, idem_key
    )


async def book(conn: AsyncConnection, req: BookRequest, idem_key: str) -> Outcome:
    return await _create(
        conn, "bookings", "bkg", "booking_id", "book", req, "build_ref", req.build_ref, idem_key
    )


async def cancel_booking(
    conn: AsyncConnection, req: CancelBookingRequest, idem_key: str
) -> Outcome:
    return await _cancel(
        conn, "bookings", "bkg", "booking_id", "booked", req.booking_id, req.case_ref, idem_key
    )


@dataclass(frozen=True)
class Operation:
    path: str
    request: type[BaseModel]
    handler: object  # async (conn, req, idem_key) -> Outcome


OPERATIONS: dict[str, list[Operation]] = {
    "stockroom": [
        Operation("/reserve", ReserveRequest, reserve),
        Operation("/release", ReleaseRequest, release),
    ],
    "workshop": [
        Operation("/build", BuildRequest, build),
        Operation("/cancel", CancelBuildRequest, cancel_build),
    ],
    "sleigh": [
        Operation("/book", BookRequest, book),
        Operation("/cancel", CancelBookingRequest, cancel_booking),
    ],
}
