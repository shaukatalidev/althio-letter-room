"""SimClient maps every way a call can fail to the right error type."""

import asyncio

import httpx
import pytest

from letter_room.clients.sims import (
    SimClient,
    SimRateLimited,
    SimRejected,
    SimTimeout,
    SimUnavailable,
)


def client_for(handler, **kw) -> SimClient:
    return SimClient(
        base_urls={s: f"http://{s}" for s in ("stockroom", "workshop", "sleigh")},
        transport=httpx.MockTransport(handler),
        **kw,
    )


def call(client: SimClient):
    return asyncio.run(
        client.call("stockroom", "reserve", {"case_ref": "NP-0001", "sku": "KITE"}, "k")
    )


def respond(status, body=None, headers=None):
    return lambda request: httpx.Response(status, json=body or {}, headers=headers)


def test_success_returns_result_and_sends_the_key():
    seen = {}

    def handler(request):
        seen["key"] = request.headers["Idempotency-Key"]
        return httpx.Response(
            201, json={"result": {"reservation_id": "res_1"}, "call_no": 7, "replayed": True}
        )

    result = call(client_for(handler))
    assert (result.data, result.call_no, result.replayed) == ({"reservation_id": "res_1"}, 7, True)
    assert seen["key"] == "k"


@pytest.mark.parametrize(
    ("handler", "error", "retryable"),
    [
        (
            respond(500, {"error": {"code": "internal_error", "message": "boom"}}),
            SimUnavailable,
            True,
        ),
        (respond(504, {"error": {"code": "timeout", "message": "slow"}}), SimTimeout, True),
        (respond(409, {"error": {"code": "out_of_stock", "message": "none"}}), SimRejected, False),
        (respond(404, {"error": {"code": "unknown_sku", "message": "?"}}), SimRejected, False),
    ],
)
def test_error_statuses(handler, error, retryable):
    with pytest.raises(error) as e:
        call(client_for(handler))
    assert e.value.retryable is retryable


def test_rate_limit_carries_retry_after():
    with pytest.raises(SimRateLimited) as e:
        call(client_for(respond(429, {"error": {"code": "rate_limited"}}, {"Retry-After": "7"})))
    assert e.value.retry_after == 7


def test_client_timeout_and_connection_errors():
    def times_out(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(SimTimeout):
        call(client_for(times_out))
    with pytest.raises(SimUnavailable):
        call(client_for(refused))


def test_kill_marker_kills_before_the_response_is_used():
    killed = []

    def on_kill():
        killed.append(True)
        raise SystemExit  # stands in for SIGKILL: nothing after this runs

    handler = respond(201, {"result": {}, "call_no": 1}, {"X-Sim-Fault": "kill_worker"})
    with pytest.raises(SystemExit):
        call(client_for(handler, on_kill=on_kill))
    assert killed == [True]
