"""Live updates for the desk: Postgres NOTIFY → one listener → every browser over SSE.

Every app.events insert notifies `letter_events` with {id, case_ref, type}. The API holds
one LISTEN connection and fans each notice out to the connected browsers. Messages stay
small: the browser refetches what changed, so there is no second copy of the data model.

Each SSE message carries the event id. A browser that reconnects sends Last-Event-ID and
gets what it missed from app.events, so a dropped connection loses nothing.
"""

import asyncio
import contextlib
import json
import logging

import psycopg

log = logging.getLogger("letter_room.api.stream")

CHANNEL = "letter_events"
HEARTBEAT_S = 15


class Broadcaster:
    def __init__(self, db_url: str) -> None:
        self.db_url = db_url
        self.subscribers: set[asyncio.Queue] = set()
        self.connected = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _listen(self) -> None:
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self.db_url, autocommit=True
                ) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    self.connected.set()
                    async for notice in conn.notifies():
                        self.publish(json.loads(notice.payload))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  the database went away: retry
                log.warning("event listener lost its connection (%s); retrying", e)
            self.connected.clear()
            # Tell browsers to catch up from their last id once we're back.
            self.publish({"type": "listener.reconnected"})
            await asyncio.sleep(2)

    def publish(self, message: dict) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                # A browser this far behind is told to reload everything instead.
                while not q.empty():
                    q.get_nowait()
                q.put_nowait({"type": "resync"})

    @contextlib.contextmanager
    def subscribe(self):
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self.subscribers.add(q)
        try:
            yield q
        finally:
            self.subscribers.discard(q)


def sse(message: dict) -> str:
    head = f"id: {message['id']}\n" if message.get("id") else ""
    return f"{head}data: {json.dumps(message, default=str)}\n\n"
