"""`data.workspaces.wait_until_ready`: a new workspace's storage is made in the background (M8973).

Hermetic: an httpx MockTransport answers each GET in turn, and a fake clock stands in for
`time.monotonic` and `time.sleep`, so nothing really sleeps and every wait is measured.
"""

from __future__ import annotations

import httpx
import pytest
from flowpydisk import Data, FlowpyDiskError

KEY = "fdd_secretkeyvalue123"
WS = "11111111-1111-4111-8111-111111111111"


def _ws(status):
    return {"id": WS, "label": "Acme", "storage": {"status": status, "region": "ap-south-2"}}


class Clock:
    """`monotonic` reads the fake time, `sleep` moves it on and records each wait."""

    def __init__(self):
        self.now = 1000.0
        self.slept: list[float] = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr("flowpydisk.data.time.monotonic", c.monotonic)
    monkeypatch.setattr("flowpydisk.data.time.sleep", c.sleep)
    return c


def _client(statuses):
    """A client whose GETs answer these storage statuses in order, the last one repeated."""
    seen: list[httpx.Request] = []
    queue = list(statuses)

    def handler(request):
        seen.append(request)
        status = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(200, json=_ws(status))

    return Data(api_key=KEY, transport=httpx.MockTransport(handler), retries=0), seen


def test_ready_at_once_returns_the_workspace_without_sleeping(clock):
    data, seen = _client(["ready"])
    ws = data.workspaces.wait_until_ready(WS)
    assert ws["storage"]["status"] == "ready" and ws["id"] == WS
    assert len(seen) == 1 and seen[0].method == "GET" and seen[0].url.path == f"/data/v1/workspaces/{WS}"
    assert clock.slept == []


def test_ready_after_polls_waits_the_interval_between_gets(clock):
    data, seen = _client(["pending", "pending", "ready"])
    ws = data.workspaces.wait_until_ready(WS, interval=2.5)
    assert ws["storage"]["status"] == "ready"
    assert len(seen) == 3
    assert clock.slept == [2.5, 2.5]


@pytest.mark.parametrize("status", ["failed", "none", "removed"])
def test_a_status_that_never_becomes_ready_raises_at_once(clock, status):
    data, seen = _client(["pending", status])
    with pytest.raises(FlowpyDiskError) as err:
        data.workspaces.wait_until_ready(WS)
    assert err.value.code == "storage_not_ready"
    assert err.value.detail["storage"]["status"] == status
    assert status in str(err.value)
    assert len(seen) == 2 and clock.slept == [1.0]


def test_timeout_raises_with_the_last_workspace_seen(clock):
    data, seen = _client(["pending"])
    with pytest.raises(FlowpyDiskError) as err:
        data.workspaces.wait_until_ready(WS, timeout=5, interval=2)
    assert err.value.code == "storage_not_ready"
    assert err.value.detail["storage"]["status"] == "pending"
    assert "5" in str(err.value)
    # Waits 2, 2, then the 1 s left, then one last look: never past the deadline.
    assert clock.slept == [2, 2, 1]
    assert sum(clock.slept) == 5 and len(seen) == 4


def test_ready_on_the_last_look_before_the_deadline_is_returned(clock):
    data, _ = _client(["pending", "pending", "ready"])
    ws = data.workspaces.wait_until_ready(WS, timeout=2, interval=1)
    assert ws["storage"]["status"] == "ready"


def test_an_unknown_status_keeps_waiting(clock):
    data, seen = _client(["provisioning", "ready"])
    assert data.workspaces.wait_until_ready(WS)["storage"]["status"] == "ready"
    assert len(seen) == 2


@pytest.mark.parametrize("kwargs", [{"timeout": -1}, {"interval": 0}, {"interval": -0.5}])
def test_bad_timeout_or_interval_is_refused_before_any_call(clock, kwargs):
    data, seen = _client(["ready"])
    with pytest.raises(ValueError):
        data.workspaces.wait_until_ready(WS, **kwargs)
    assert seen == []


def test_a_404_is_raised_as_the_api_said(clock):
    def handler(request):
        return httpx.Response(404, json={"code": "not_found", "detail": "That workspace was not found."})

    data = Data(api_key=KEY, transport=httpx.MockTransport(handler), retries=0)
    with pytest.raises(FlowpyDiskError) as err:
        data.workspaces.wait_until_ready(WS)
    assert err.value.status == 404 and err.value.code == "not_found"
