"""M9246: what the client does when an answer is lost, for both clients: what it sends again, what it raises, how long
it waits, and that a saved write is never reported as a conflict with itself."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
from flowpydisk import (
    ConnectionFailed,
    Data,
    EstimateOverBalance,
    FlowpyDisk,
    FlowpyDiskError,
    NotFound,
    VersionConflict,
)

WS = "11111111-2222-3333-4444-555555555555"
READ_TIMEOUT = httpx.ReadTimeout("slow")


@pytest.fixture
def waits(monkeypatch):
    waited: list[float] = []
    monkeypatch.setattr("flowpydisk._client.time.sleep", waited.append)
    return waited


class Server:
    """Answers each request with the next of `replies` (an exception is raised), and repeats the last one."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def __call__(self, request):
        self.seen.append(request)
        reply = self.replies[0] if len(self.replies) == 1 else self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def keys(self):
        return [r.headers.get("Idempotency-Key") for r in self.seen]


def _ok(body=None):
    return httpx.Response(200, json=body or {"ok": 1})


def _data(srv, **kw):
    return Data(api_key="fdd_x", transport=httpx.MockTransport(srv), **kw)


@pytest.mark.parametrize("lost", [httpx.ConnectError("x"), READ_TIMEOUT, httpx.RemoteProtocolError("cut")])
def test_a_read_is_sent_again_when_no_answer_came(waits, lost):
    srv = Server(lost, _ok())
    assert _data(srv).me() == {"ok": 1}
    assert len(srv.seen) == 2 and waits == [0.5]


def test_a_keyed_write_is_sent_again_with_its_key(waits):
    srv = Server(READ_TIMEOUT, _ok())
    _data(srv).workspaces.create("A", idempotency_key="k")
    assert srv.keys == ["k", "k"]


@pytest.mark.parametrize(
    "write",
    [
        lambda d: d.workspaces.create("A"),
        lambda d: d.workspaces.rename(WS, "B"),
        lambda d: d.workspaces.delete(WS),
        lambda d: d.records.put(WS, "c", "e", {}),
    ],
)
def test_a_write_without_a_key_is_sent_once(waits, write):
    srv = Server(READ_TIMEOUT)
    with pytest.raises(ConnectionFailed) as err:
        write(_data(srv))
    assert len(srv.seen) == 1 and waits == []
    assert isinstance(err.value, FlowpyDiskError) and err.value.__cause__ is READ_TIMEOUT
    assert err.value.status is None and "ReadTimeout" in str(err.value)


def test_retries_end_in_the_sdks_own_error_in_both_clients(waits):
    for client in (_data, lambda s: FlowpyDisk(api_key="fd_x", transport=httpx.MockTransport(s))):
        srv = Server(httpx.ConnectError("down"))
        with pytest.raises(ConnectionFailed):
            client(srv).request("GET", "me")
        assert len(srv.seen) == 3


def test_an_upload_that_gets_no_answer_does_not_show_its_link(monkeypatch):
    srv = Server(_ok({"file": {"id": "f"}, "upload_url": "https://s.example/x?sig=secret"}))

    def put(*a, **kw):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr("flowpydisk.data_files.httpx.put", put)
    with pytest.raises(ConnectionFailed) as err:
        _data(srv).files.upload(WS, b"a", name="a.txt")
    assert "secret" not in str(err.value)


@pytest.mark.parametrize(
    ("told", "waited"), [("7", 7.0), ("86400", 60.0), ("inf", 0.5), ("nan", 0.5), ("-3", 0.5), ("soon", 0.5)]
)
def test_a_retry_never_waits_longer_than_a_minute(waits, told, waited):
    srv = Server(httpx.Response(429, json={"code": "throttled"}, headers={"Retry-After": told}), _ok())
    _data(srv).me()
    assert waits == [waited]


class Store:
    """One record behind the server's own rules: a version check, and one run per idempotency key."""

    def __init__(self, *lost):
        self.version, self.kept, self.lost, self.runs = 3, {}, list(lost), 0

    def __call__(self, request):
        key = request.headers.get("Idempotency-Key")
        if key is None or key not in self.kept:
            sent = json.loads(request.content or b"{}").get("if_version") or int(request.url.params["if_version"])
            if sent != self.version:
                return httpx.Response(409, json={"code": "version_conflict", "current": {"version": self.version}})
            self.version += 1
            self.runs += 1
            self.kept[key] = {"version": self.version}
        lost = self.lost.pop(0) if self.lost else None
        if isinstance(lost, Exception):
            raise lost
        return lost or httpx.Response(200, json=self.kept[key])


@pytest.mark.parametrize("lost", [httpx.Response(502), httpx.Response(504), READ_TIMEOUT])
@pytest.mark.parametrize("op", ["put", "delete"])
def test_a_saved_write_whose_answer_was_lost_is_not_a_conflict(waits, lost, op):
    store = Store(lost)
    records = _data(store).records
    if op == "put":
        saved = records.put(WS, "c", "e", {"a": 1}, if_version=3)
    else:
        saved = records.delete(WS, "c", "e", if_version=3)
    assert saved == {"version": 4} and store.runs == 1


def test_a_real_conflict_is_still_one(waits):
    store = Store()
    with pytest.raises(VersionConflict) as err:
        _data(store).records.put(WS, "c", "e", {}, if_version=2)
    assert err.value.current == {"version": 3}


def test_each_guarded_write_has_its_own_key_and_an_unguarded_one_has_none(waits):
    srv = Server(_ok())
    records = _data(srv).records
    records.put(WS, "c", "e", {}, if_version=1)
    records.put(WS, "c", "e", {}, if_version=1)
    records.put(WS, "c", "e", {})
    assert srv.keys[0] and srv.keys[1] and srv.keys[0] != srv.keys[1] and srv.keys[2] is None
    app = FlowpyDisk(api_key="fd_x", transport=httpx.MockTransport(srv))
    app.storage.update_content_files("f", json={}, if_match='"a"')
    assert srv.keys[-1]


def test_a_stored_first_answer_is_not_asked_for_again(waits):
    srv = Server(httpx.Response(500, json={"detail": "x"}, headers={"Idempotent-Replay": "true"}))
    with pytest.raises(FlowpyDiskError):
        _data(srv).workspaces.create("A", idempotency_key="k")
    assert len(srv.seen) == 1


def test_a_first_attempt_still_running_is_waited_for(waits):
    running = httpx.Response(409, json={"code": "idempotency_in_progress"}, headers={"Retry-After": "1"})
    srv = Server(READ_TIMEOUT, running, _ok({"version": 4}))
    assert _data(srv).records.put(WS, "c", "e", {}, if_version=3) == {"version": 4}
    assert waits == [0.5, 1.0]


def test_an_estimate_over_the_balance_carries_the_estimate():
    body = {"code": "estimate_over_balance", "what": "w", "why": "y", "detail": "y", "estimate": {"credits": "12.500"}}
    with pytest.raises(EstimateOverBalance) as err:
        _data(Server(httpx.Response(402, json=body))).workspaces.describe(WS, all=True)
    assert err.value.estimate == {"credits": "12.500"}


# --- the last step of an upload -------------------------------------------------------------------------------------

LOST = [httpx.Response(502), httpx.Response(504), httpx.Response(429), READ_TIMEOUT]


@pytest.fixture
def stored(monkeypatch):
    monkeypatch.setattr("flowpydisk.data_files.httpx.put", lambda *a, **kw: httpx.Response(200))


@pytest.mark.parametrize("lost", LOST)
def test_an_upload_is_not_lost_with_the_answer_to_its_last_step(waits, stored, lost):
    begun = _ok({"file": {"id": "f"}, "upload_url": "https://s.example/x"})
    srv = Server(begun, lost, lost, _ok({"id": "f", "status": "ready"}))
    assert _data(srv).files.upload(WS, b"a", name="a.txt")["status"] == "ready"
    assert [r.url.path.rsplit("/", 1)[-1] for r in srv.seen] == ["files", "complete", "complete", "complete"]


@pytest.mark.parametrize("lost", LOST)
def test_a_replacement_is_not_lost_with_the_answer_to_its_last_step(waits, stored, lost):
    begun = _ok({"file": {"id": "f"}, "replacement": {"id": "r"}, "upload_url": "https://s.example/x"})
    srv = Server(begun, lost, _ok({"file": {"id": "f"}, "replaced": True}))
    assert _data(srv).files.replace(WS, "f", b"a")["replaced"] is True
    assert [json.loads(r.content) for r in srv.seen[1:]] == [{"replacement_id": "r"}] * 2


def test_beginning_an_upload_is_still_sent_once(waits):
    srv = Server(httpx.Response(502))
    with pytest.raises(FlowpyDiskError):
        _data(srv).files.upload(WS, b"a", name="a.txt")
    assert len(srv.seen) == 1


class _Storage(BaseHTTPRequestHandler):
    def do_PUT(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        """Quiet."""


@pytest.mark.parametrize("after", [b"0123456789 and more", b"0"])
def test_a_file_that_changes_while_it_is_sent_says_so(tmp_path, after):
    src = tmp_path / "a.txt"
    src.write_bytes(b"0123456789")
    storage = HTTPServer(("127.0.0.1", 0), _Storage)
    threading.Thread(target=storage.serve_forever, daemon=True).start()

    def api(request):
        src.write_bytes(after)
        url = f"http://127.0.0.1:{storage.server_address[1]}/x?sig=secret"
        return httpx.Response(201, json={"file": {"id": "f"}, "upload_url": url})

    try:
        with pytest.raises(FlowpyDiskError, match="changed while it was being uploaded") as err:
            _data(api).files.upload(WS, src)
    finally:
        storage.shutdown()
        storage.server_close()
    assert err.value.code == "file_changed" and "secret" not in str(err.value)


# --- a delete that was done -----------------------------------------------------------------------------------------

GONE = httpx.Response(404, json={"code": "not_found"})


@pytest.mark.parametrize("lost", [httpx.Response(502), httpx.Response(504)])
def test_a_delete_that_was_done_but_answered_by_an_error_is_done(waits, lost):
    srv = Server(lost, GONE)
    assert _data(srv).memories.delete(WS, "m") is None and len(srv.seen) == 2


def test_a_delete_of_what_is_not_there_is_still_not_found(waits):
    for replies in ((GONE,), (httpx.Response(429), GONE)):  # a 429 did nothing
        with pytest.raises(NotFound):
            _data(Server(*replies)).memories.delete(WS, "m")


def test_only_a_delete_reads_a_404_as_done(waits):
    with pytest.raises(NotFound):
        _data(Server(httpx.Response(502), GONE)).memories.get(WS, "m")


# --- an id that would move the call to another address --------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", ".", ".."])
@pytest.mark.parametrize(
    "call",
    [
        lambda d, bad: d.records.delete(WS, "orders", bad),
        lambda d, bad: d.records.get(WS, bad, "o-1"),
        lambda d, bad: d.files.restore(WS, bad),
        lambda d, bad: d.workspaces.delete(bad),
    ],
)
def test_an_id_that_is_no_path_segment_is_refused_before_anything_is_sent(call, bad):
    srv = Server(_ok())
    with pytest.raises(ValueError, match="can't be used"):
        call(_data(srv), bad)
    assert srv.seen == []


def test_an_id_with_dots_in_it_is_fine():
    srv = Server(_ok())
    _data(srv).records.get(WS, "orders", "...")
    _data(srv).records.get(WS, "orders", "a..b/../c")
    assert srv.seen[0].url.raw_path.endswith(b"/records/...")
    assert srv.seen[1].url.raw_path.endswith(b"/records/a..b%2F..%2Fc")
