"""The worker's HTTP client for the simulators.

Turns every way a call can go wrong into a typed error the Hatchet tasks map to
retry / retry-after / give up. See docs/sims.md.
"""

import os
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

KILL_HEADER = "X-Sim-Fault"

PATHS = {
    ("stockroom", "reserve"): "/reserve",
    ("stockroom", "release"): "/release",
    ("workshop", "build"): "/build",
    ("workshop", "cancel"): "/cancel",
    ("sleigh", "book"): "/book",
    ("sleigh", "cancel"): "/cancel",
}

DEFAULT_TIMEOUTS = {"stockroom": 8.0, "workshop": 30.0, "sleigh": 8.0}
DEFAULT_PORTS = {"stockroom": 8101, "workshop": 8102, "sleigh": 8103}


class SimError(Exception):
    retryable = True

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class SimTimeout(SimError):
    """No answer in time. The effect may or may not have happened, so retry with the same key."""


class SimUnavailable(SimError):
    """Connection failed or a 5xx. Nothing was committed."""


class SimRateLimited(SimError):
    def __init__(self, message: str, *, retry_after: float, **kw):
        super().__init__(message, **kw)
        self.retry_after = retry_after


class SimRejected(SimError):
    """A 4xx the service will keep giving: retrying won't help."""

    retryable = False


@dataclass
class ToolResult:
    data: dict
    call_no: int
    replayed: bool
    latency_ms: int
    status: int = 200


def kill_this_process() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


class SimClient:
    def __init__(
        self,
        base_urls: dict[str, str] | None = None,
        timeouts: dict[str, float] | None = None,
        on_kill: Callable[[], None] = kill_this_process,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_urls = base_urls or {
            s: os.environ.get(f"{s.upper()}_URL", f"http://localhost:{p}")
            for s, p in DEFAULT_PORTS.items()
        }
        self.timeouts = timeouts or {
            s: float(os.environ.get(f"SIM_TIMEOUT_{s.upper()}_S", t))
            for s, t in DEFAULT_TIMEOUTS.items()
        }
        self.on_kill = on_kill
        self.transport = transport

    async def call(self, service: str, op: str, payload: dict, idem_key: str) -> ToolResult:
        url = self.base_urls[service] + PATHS[(service, op)]
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=self.timeouts[service], transport=self.transport
            ) as client:
                resp = await client.post(url, json=payload, headers={"Idempotency-Key": idem_key})
        except httpx.TimeoutException as e:
            raise SimTimeout(f"{service} did not answer in {self.timeouts[service]}s") from e
        except httpx.TransportError as e:
            raise SimUnavailable(f"could not reach {service}: {e}") from e

        if resp.headers.get(KILL_HEADER) == "kill_worker":
            self.on_kill()  # never returns in production: the process is gone

        body = _json(resp)
        err = body.get("error") or {}
        msg = err.get("message") or f"{service} answered {resp.status_code}"
        code = err.get("code")
        if resp.status_code == 429:
            retry_after = float(resp.headers.get("Retry-After", "1"))
            raise SimRateLimited(msg, retry_after=retry_after, status=429, code=code)
        if resp.status_code == 504:
            raise SimTimeout(msg, status=504, code=code)
        if resp.status_code >= 500:
            raise SimUnavailable(msg, status=resp.status_code, code=code)
        if resp.status_code >= 400:
            raise SimRejected(msg, status=resp.status_code, code=code)
        return ToolResult(
            data=body["result"],
            call_no=body["call_no"],
            replayed=body.get("replayed", False),
            latency_ms=int((time.monotonic() - started) * 1000),
            status=resp.status_code,
        )


def _json(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}
