"""`flowpydisk.Data`: the developer data client (DATA_LAYER_SPLIT_PLAN 19.7).

Hermetic: an httpx MockTransport stands in for the server, so every assertion is
about the request that left (method, path, query, body, headers) and how the
reply was read. Spec coverage is held in test_generated.py (it reads the spec).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

import httpx
import pytest
from flowpydisk import (
    App,
    AuthError,
    Data,
    FlowpyDisk,
    FlowpyDiskError,
    KeyLimitReached,
    LimitExceeded,
    NotFound,
    verify_webhook,
)
from flowpydisk._errors import (
    BatchRefused,
    CapabilityOff,
    CollectionModeConflict,
    ExternalRefTaken,
    FactNotCurrentError,
    Forbidden,
    InvalidCredentials,
    OutOfCredits,
    RecordTooLarge,
    ReplacementClosed,
    RequestTooLarge,
    StorageNeedsCredits,
    TestWorkspaceFull,
    VersionConflict,
    WorkspaceLimit,
    WrongRegion,
)

KEY = "fdd_secretkeyvalue123"
WS = "11111111-1111-4111-8111-111111111111"


class Server:
    """Queue replies, record requests."""

    def __init__(self):
        self.seen: list[httpx.Request] = []
        self.replies: list[httpx.Response] = []

    def reply(self, status=200, body=None, headers=None):
        content = b"" if body is None else json.dumps(body).encode()
        self.replies[:] = [
            httpx.Response(status, content=content, headers={"content-type": "application/json", **(headers or {})})
        ]

    def __call__(self, request):
        self.seen.append(request)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]

    @property
    def last(self):
        return self.seen[-1]

    def body(self):
        return json.loads(self.last.content)


@pytest.fixture
def srv():
    return Server()


@pytest.fixture
def data(srv):
    srv.reply(200, {})
    c = Data(api_key=KEY, transport=httpx.MockTransport(srv), retries=0)
    yield c
    c.close()


def path(srv):
    return srv.last.url.raw_path.decode()


def test_default_base_url_and_bearer(data, srv):
    data.me()
    assert str(srv.last.url) == "https://app.flowpydisk.com/data/v1/me"
    assert srv.last.headers["authorization"] == f"Bearer {KEY}"
    assert srv.last.headers["user-agent"].startswith("flowpydisk-python/")


def test_a_key_is_required():
    with pytest.raises(ValueError):
        Data(api_key="")


def test_the_key_is_never_in_repr_or_logs(data, srv, caplog):
    caplog.set_level(logging.DEBUG)
    data.me()
    assert KEY not in repr(data)
    assert KEY not in str(data)
    assert KEY not in caplog.text
    srv.reply(401, {"code": "invalid_credentials", "detail": "Bad credential."})
    with pytest.raises(InvalidCredentials) as err:
        data.me()
    assert KEY not in str(err.value)
    assert KEY not in repr(err.value)


def test_app_is_the_existing_client():
    assert App is FlowpyDisk


# -- workspaces ---------------------------------------------------------


def test_me(data, srv):
    srv.replies[:] = [httpx.Response(200, json={"account": {"id": "a"}})]
    assert data.me() == {"account": {"id": "a"}}
    assert srv.last.method == "GET" and path(srv) == "/data/v1/me"


def test_credits(data, srv):
    srv.replies[:] = [httpx.Response(200, json={"credits": {"balance": "1.000", "unlimited": False}})]
    assert data.credits(limit=5)["credits"]["balance"] == "1.000"
    assert srv.last.method == "GET" and srv.last.url.path == "/data/v1/credits" and srv.last.url.params["limit"] == "5"


def test_usage(data, srv):
    srv.replies[:] = [httpx.Response(200, json={"credits": {"spent": "1.000"}})]
    assert data.usage(date_from="2026-12-01", date_to="2026-12-31")["credits"]["spent"] == "1.000"
    assert srv.last.method == "GET" and srv.last.url.path == "/data/v1/usage"
    assert srv.last.url.params["from"] == "2026-12-01" and srv.last.url.params["to"] == "2026-12-31"
    data.usage()
    assert "from" not in srv.last.url.params and "to" not in srv.last.url.params
    assert "by" not in srv.last.url.params
    data.usage(by_day=True)
    assert srv.last.url.params["by"] == "day"


def test_workspaces_list_sends_paging(data, srv):
    data.workspaces.list(page=2, page_size=10)
    assert srv.last.method == "GET"
    assert srv.last.url.path == "/data/v1/workspaces"
    assert dict(srv.last.url.params) == {"page": "2", "page_size": "10"}


def test_workspaces_list_default_sends_no_params(data, srv):
    data.workspaces.list()
    assert dict(srv.last.url.params) == {}


def test_workspaces_list_deleted_sends_the_flag_only_when_true(data, srv):
    data.workspaces.list(deleted=True, page=2)
    assert srv.last.url.path == "/data/v1/workspaces"
    assert dict(srv.last.url.params) == {"page": "2", "deleted": "true"}
    data.workspaces.list(deleted=False)
    assert dict(srv.last.url.params) == {}


def test_workspaces_iter_follows_next_page(data, srv):
    srv.replies[:] = [
        httpx.Response(200, json={"results": [{"id": "a"}, {"id": "b"}], "next_page": 2}),
        httpx.Response(200, json={"results": [{"id": "c"}], "next_page": None}),
    ]
    assert [w["id"] for w in data.workspaces.iter(page_size=2)] == ["a", "b", "c"]
    assert [r.url.params["page"] for r in srv.seen] == ["1", "2"]
    assert srv.seen[0].url.params["page_size"] == "2"


def test_workspaces_create_get_rename_delete(data, srv):
    data.workspaces.create("Acme")
    assert (srv.last.method, srv.last.url.path, srv.body()) == ("POST", "/data/v1/workspaces", {"label": "Acme"})
    data.workspaces.create("Acme", external_ref="cust-1")
    assert srv.body() == {"label": "Acme", "external_ref": "cust-1"}
    data.workspaces.get(WS)
    assert (srv.last.method, srv.last.url.path) == ("GET", f"/data/v1/workspaces/{WS}")
    data.workspaces.rename(WS, "New")
    assert (srv.last.method, srv.last.url.path, srv.body()) == ("PATCH", f"/data/v1/workspaces/{WS}", {"label": "New"})
    srv.replies[:] = [httpx.Response(204)]
    assert data.workspaces.delete(WS) is None
    assert (srv.last.method, srv.last.url.path) == ("DELETE", f"/data/v1/workspaces/{WS}")


def test_workspaces_restore_posts_and_a_passed_window_keeps_its_code(data, srv):
    srv.replies[:] = [httpx.Response(200, json={"id": WS, "label": "Acme"})]
    assert data.workspaces.restore(WS) == {"id": WS, "label": "Acme"}
    assert (srv.last.method, srv.last.url.path) == ("POST", f"/data/v1/workspaces/{WS}/restore")
    srv.replies[:] = [
        httpx.Response(
            410,
            json={"code": "restore_expired", "what": "x", "why": "too late", "next": "y", "detail": "too late"},
        )
    ]
    with pytest.raises(FlowpyDiskError) as caught:
        data.workspaces.restore(WS)
    assert caught.value.status == 410 and caught.value.code == "restore_expired"


# -- collections --------------------------------------------------------


def test_collections(data, srv):
    data.collections.put(WS, "orders", "sync")
    assert (srv.last.method, srv.last.url.path, srv.body()) == (
        "PUT",
        f"/data/v1/workspaces/{WS}/collections/orders",
        {"mode": "sync"},
    )
    data.collections.list(WS)
    assert (srv.last.method, srv.last.url.path) == ("GET", f"/data/v1/workspaces/{WS}/collections")
    data.collections.get(WS, "orders")
    assert srv.last.url.path == f"/data/v1/workspaces/{WS}/collections/orders"
    srv.replies[:] = [httpx.Response(204)]
    assert data.collections.delete(WS, "orders") is None
    assert srv.last.method == "DELETE"


def test_collection_mode_is_checked_before_sending(data, srv):
    data.me()
    n = len(srv.seen)
    with pytest.raises(ValueError):
        data.collections.put(WS, "orders", "bogus")
    assert len(srv.seen) == n


# -- records ------------------------------------------------------------

R = f"/data/v1/workspaces/{WS}/collections/orders/records"


def test_record_put_store_and_sync(data, srv):
    data.records.put(WS, "orders", "o-1", {"a": 1}, tags=["x"], if_version=3)
    assert (srv.last.method, srv.last.url.path) == ("PUT", f"{R}/o-1")
    assert srv.body() == {"data": {"a": 1}, "tags": ["x"], "if_version": 3}
    data.records.put(WS, "orders", "o-1", {"a": 1}, version=7)
    assert srv.body() == {"data": {"a": 1}, "version": 7}
    data.records.put(WS, "orders", "o-1", {"a": 1})
    assert srv.body() == {"data": {"a": 1}}


def test_record_put_refuses_both_versions(data, srv):
    with pytest.raises(ValueError):
        data.records.put(WS, "orders", "o-1", {}, if_version=1, version=2)


def test_external_id_is_path_quoted(data, srv):
    data.records.get(WS, "orders", "a/b c")
    assert srv.last.url.raw_path.decode() == f"{R}/a%2Fb%20c"


def test_record_create_get_delete(data, srv):
    data.records.create(WS, "orders", {"a": 1}, tags=["t"])
    assert (srv.last.method, srv.last.url.path, srv.body()) == ("POST", R, {"data": {"a": 1}, "tags": ["t"]})
    data.records.create(WS, "orders", {"a": 1})
    assert srv.body() == {"data": {"a": 1}}
    data.records.get(WS, "orders", "o-1")
    assert (srv.last.method, srv.last.url.path) == ("GET", f"{R}/o-1")
    data.records.delete(WS, "orders", "o-1", if_version=2)
    assert (srv.last.method, dict(srv.last.url.params)) == ("DELETE", {"if_version": "2"})
    data.records.delete(WS, "orders", "o-1", version=9)
    assert dict(srv.last.url.params) == {"version": "9"}
    data.records.delete(WS, "orders", "o-1")
    assert dict(srv.last.url.params) == {}
    with pytest.raises(ValueError):
        data.records.delete(WS, "orders", "o-1", if_version=1, version=2)


def test_record_list_query(data, srv):
    data.records.list(
        WS,
        "orders",
        tags=["a", "b"],
        where={"n": 5, "s": "5", "ok": True, "name": "ann"},
        updated_since="2026-01-01T00:00:00Z",
        limit=20,
    )
    q = srv.last.url.params
    assert q.get_list("tag") == ["a", "b"]
    assert q["where.n"] == "5"
    assert q["where.s"] == '"5"'
    assert q["where.ok"] == "true"
    assert q["where.name"] == '"ann"'
    assert q["updated_since"] == "2026-01-01T00:00:00Z"
    assert q["limit"] == "20"
    assert "cursor" not in q and "include_deleted" not in q
    data.records.list(WS, "orders", cursor="c1", include_deleted=True)
    assert srv.last.url.params["cursor"] == "c1"
    assert srv.last.url.params["include_deleted"] == "true"


def test_record_iter_follows_cursor(data, srv):
    srv.replies[:] = [
        httpx.Response(200, json={"results": [{"external_id": "a"}], "next_cursor": "c1"}),
        httpx.Response(200, json={"results": [{"external_id": "b"}], "next_cursor": None}),
    ]
    got = [r["external_id"] for r in data.records.iter(WS, "orders", tags=["t"], limit=1)]
    assert got == ["a", "b"]
    assert "cursor" not in srv.seen[0].url.params
    assert srv.seen[1].url.params["cursor"] == "c1"
    assert srv.seen[1].url.params["tag"] == "t"


def test_record_batch(data, srv):
    items = [{"op": "upsert", "external_id": "a", "version": 2, "data": {"x": 1}}]
    data.records.batch(WS, "orders", items)
    assert (srv.last.method, srv.last.url.path, srv.body()) == ("POST", f"{R}/batch", {"items": items})


def test_an_atomic_batch_raises_with_every_result(data, srv):
    """M9251: a refused item raises only when the batch is atomic, and the reply says which it was."""
    items = [{"op": "upsert", "data": {"x": 1}}, {"op": "delete", "external_id": "b", "if_version": 2}]
    results = [
        {"external_id": None, "applied": False, "reason": "not_applied", "version": None, "created": False},
        {"external_id": "b", "applied": False, "reason": "error", "version": 3, "created": False, "error": "E"},
    ]
    srv.reply(409, {"code": "batch_refused", "what": "w", "why": "y", "next": "n", "detail": "y", "results": results})
    with pytest.raises(BatchRefused) as err:
        data.records.batch(WS, "orders", items, atomic=True)
    assert err.value.results == results
    assert srv.body() == {"items": items, "atomic": True}


def test_every_batch_carries_a_key_of_its_own_and_its_retries_the_same(srv, monkeypatch):
    """A store batch sent again without one would write again (M9251)."""
    keys = _keyed(srv, monkeypatch, lambda c: c.records.batch(WS, "orders", []))
    assert len(set(keys)) == 1 and keys[0] and len(keys) == 3
    again = _keyed(srv, monkeypatch, lambda c: c.records.batch(WS, "orders", []))
    assert again[-1] != keys[0]


# -- errors -------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "cls", "parent"),
    [
        (401, "invalid_credentials", InvalidCredentials, AuthError),
        (403, "forbidden", Forbidden, AuthError),
        (403, "capability_off", CapabilityOff, AuthError),
        (402, "out_of_credits", OutOfCredits, LimitExceeded),
        (402, "key_limit_reached", KeyLimitReached, LimitExceeded),
        (402, "storage_needs_credits", StorageNeedsCredits, LimitExceeded),
        (409, "workspace_limit", WorkspaceLimit, LimitExceeded),
        (409, "test_workspace_full", TestWorkspaceFull, LimitExceeded),
        (413, "record_too_large", RecordTooLarge, LimitExceeded),
        (413, "request_too_large", RequestTooLarge, LimitExceeded),
        (409, "batch_refused", BatchRefused, FlowpyDiskError),
        (409, "replacement_closed", ReplacementClosed, FlowpyDiskError),
        (409, "collection_mode_conflict", CollectionModeConflict, FlowpyDiskError),
        (409, "external_ref_taken", ExternalRefTaken, FlowpyDiskError),
        (409, "version_conflict", VersionConflict, FlowpyDiskError),
        (404, "not_found", NotFound, FlowpyDiskError),
        (421, "wrong_region", WrongRegion, FlowpyDiskError),
    ],
)
def test_error_codes_map_to_typed_exceptions(data, srv, status, code, cls, parent):
    srv.reply(status, {"code": code, "what": "w", "why": "because", "next": "n", "detail": "because"})
    with pytest.raises(cls) as err:
        data.workspaces.get(WS)
    assert isinstance(err.value, parent)
    assert err.value.code == code and err.value.status == status
    assert "because" in str(err.value)


def test_an_unknown_code_falls_back_to_the_status_class(data, srv):
    srv.reply(403, {"code": "something_new", "detail": "x"})
    with pytest.raises(AuthError) as err:
        data.me()
    assert type(err.value) is AuthError


def test_the_credit_refusals_carry_their_numbers(data, srv):
    limit = {"limit": "5.000", "spent": "5.100", "period": "day", "resets_at": "2027-01-01T00:00:00+00:00"}
    srv.reply(402, {"code": "key_limit_reached", "detail": "x", **limit})
    with pytest.raises(KeyLimitReached) as spent:
        data.me()
    assert {name: getattr(spent.value, name) for name in limit} == limit
    sizes = {"used_bytes": 9, "free_bytes": 10, "requested_bytes": 2}
    srv.reply(402, {"code": "storage_needs_credits", "detail": "x", **sizes})
    with pytest.raises(StorageNeedsCredits) as full:
        data.me()
    assert {name: getattr(full.value, name) for name in sizes} == sizes
    sizes = {"used_bytes": 9, "limit_bytes": 10, "requested_bytes": 2}
    srv.reply(409, {"code": "test_workspace_full", "detail": "x", **sizes})
    with pytest.raises(TestWorkspaceFull) as room:
        data.me()
    assert {name: getattr(room.value, name) for name in sizes} == sizes


def test_version_conflict_carries_the_current_record(data, srv):
    cur = {"external_id": "o-1", "version": 4}
    srv.reply(409, {"code": "version_conflict", "detail": "x", "current": cur})
    with pytest.raises(VersionConflict) as err:
        data.records.put(WS, "orders", "o-1", {}, if_version=1)
    assert err.value.current == cur
    srv.reply(409, {"code": "version_conflict", "detail": "x", "current": None})
    with pytest.raises(VersionConflict) as err:
        data.records.put(WS, "orders", "o-1", {}, if_version=1)
    assert err.value.current is None


def test_the_token_error_classes_are_gone():
    """The token limit was removed (M8830, M8831): the SDK names no token error."""
    import flowpydisk
    from flowpydisk import _errors

    for name in ("InsufficientTokens", "DailyLimit"):
        assert not hasattr(flowpydisk, name) and not hasattr(_errors, name)
    assert "insufficient_tokens" not in _errors.BY_DATA_CODE and "daily_limit" not in _errors.BY_DATA_CODE


def test_a_429_is_retried(srv, monkeypatch):
    monkeypatch.setattr("flowpydisk._client.time.sleep", lambda s: None)
    c = Data(api_key=KEY, transport=httpx.MockTransport(srv), retries=2)
    srv.replies[:] = [httpx.Response(429, json={"code": "rate_limited"}), httpx.Response(200, json={"ok": 1})]
    assert c.me() == {"ok": 1}
    assert len(srv.seen) == 2
    c.close()


def test_post_is_not_retried(srv, monkeypatch):
    monkeypatch.setattr("flowpydisk._client.time.sleep", lambda s: None)
    c = Data(api_key=KEY, transport=httpx.MockTransport(srv), retries=2)
    srv.reply(503, {"code": "x"})
    with pytest.raises(FlowpyDiskError):
        c.records.create(WS, "orders", {})
    assert len(srv.seen) == 1
    c.close()


# -- files --------------------------------------------------------------

F = f"/data/v1/workspaces/{WS}/files"
FID = "22222222-2222-4222-8222-222222222222"
FILE = {"id": FID, "name": "a.txt", "status": "ready", "version": 1}


def test_files_begin_sends_only_what_was_given(data, srv):
    srv.reply(201, {"file": FILE, "upload_url": "https://r2.invalid/x"})
    out = data.files.begin(WS, "a.txt", 10, content_type="text/plain", tags=["x"], metadata={"k": 1}, external_ref="r")
    assert (srv.last.method, srv.last.url.path) == ("POST", F)
    assert srv.body() == {
        "name": "a.txt",
        "size_bytes": 10,
        "content_type": "text/plain",
        "external_ref": "r",
        "tags": ["x"],
        "metadata": {"k": 1},
    }
    assert out["upload_url"] == "https://r2.invalid/x"
    data.files.begin(WS, "a.txt", 10)
    assert srv.body() == {"name": "a.txt", "size_bytes": 10}


def test_files_complete_get_download_link(data, srv):
    data.files.complete(WS, FID)
    assert (srv.last.method, srv.last.url.path) == ("POST", f"{F}/{FID}/complete")
    data.files.get(WS, FID)
    assert (srv.last.method, srv.last.url.path) == ("GET", f"{F}/{FID}")
    data.files.download_link(WS, FID, as_attachment=True)
    assert (srv.last.method, srv.last.url.path, srv.body()) == (
        "POST",
        f"{F}/{FID}/download-link",
        {"as_attachment": True},
    )


def test_files_list_params_and_iter(data, srv):
    data.files.list(WS, status="ready", tags=["a", "b"], external_ref="r", name_prefix="x", limit=5, cursor="c")
    assert srv.last.url.params.get_list("tag") == ["a", "b"]
    assert {k: srv.last.url.params[k] for k in ("status", "external_ref", "name_prefix", "limit", "cursor")} == {
        "status": "ready",
        "external_ref": "r",
        "name_prefix": "x",
        "limit": "5",
        "cursor": "c",
    }
    srv.replies[:] = [
        httpx.Response(200, json={"results": [{"id": "a"}, {"id": "b"}], "next_cursor": "n1"}),
        httpx.Response(200, json={"results": [{"id": "c"}], "next_cursor": None}),
    ]
    assert [f["id"] for f in data.files.iter(WS, tags=["t"])] == ["a", "b", "c"]
    assert [r.url.params.get("cursor") for r in srv.seen[-2:]] == [None, "n1"]
    assert srv.seen[-1].url.params.get_list("tag") == ["t"]


def test_files_update_and_delete(data, srv):
    data.files.update(WS, FID, name="n", tags=[], if_version=2)
    assert (srv.last.method, srv.last.url.path) == ("PATCH", f"{F}/{FID}")
    assert srv.body() == {"name": "n", "tags": [], "if_version": 2}
    data.files.delete(WS, FID, if_version=3)
    assert (srv.last.method, srv.last.url.path) == ("DELETE", f"{F}/{FID}")
    assert dict(srv.last.url.params) == {"if_version": "3"}
    data.files.delete(WS, FID)
    assert dict(srv.last.url.params) == {}


def test_files_restore_and_deleted_filters(data, srv):
    srv.reply(200, {**FILE, "deleted_at": None})
    out = data.files.restore(WS, FID)
    assert out["deleted_at"] is None
    assert (srv.last.method, srv.last.url.path) == ("POST", f"{F}/{FID}/restore")
    data.files.list(WS, deleted=True)
    assert srv.last.url.params["deleted"] == "true" and "include_deleted" not in srv.last.url.params
    data.files.list(WS, include_deleted=True)
    assert srv.last.url.params["include_deleted"] == "true"
    data.files.list(WS)
    assert "deleted" not in srv.last.url.params and "include_deleted" not in srv.last.url.params


def test_files_update_conflict_carries_current(data, srv):
    srv.reply(409, {"code": "version_conflict", "detail": "at 2", "current": {**FILE, "version": 2}})
    with pytest.raises(VersionConflict) as err:
        data.files.update(WS, FID, name="n", if_version=1)
    assert err.value.current["version"] == 2


def test_files_upload_bytes_does_begin_put_complete(data, srv, monkeypatch):
    puts = []

    def fake_put(url, *, content, headers, timeout):
        puts.append((url, content, headers))
        return httpx.Response(200)

    monkeypatch.setattr("flowpydisk.data_files.httpx.put", fake_put)
    srv.replies[:] = [
        httpx.Response(201, json={"file": {**FILE, "status": "pending"}, "upload_url": "https://r2.invalid/x?sig=1"}),
        httpx.Response(200, json=FILE),
    ]
    out = data.files.upload(WS, b"hello", name="a.txt", tags=["t"])
    assert out == FILE
    assert [(r.method, r.url.path) for r in srv.seen[-2:]] == [("POST", F), ("POST", f"{F}/{FID}/complete")]
    assert json.loads(srv.seen[-2].content) == {
        "name": "a.txt",
        "size_bytes": 5,
        "content_type": "text/plain",
        "tags": ["t"],
    }
    (url, content, headers) = puts[0]
    assert url == "https://r2.invalid/x?sig=1" and content == b"hello"
    assert headers == {"Content-Type": "text/plain", "Content-Length": "5"}
    assert "authorization" not in {k.lower() for k in headers}, "the presigned URL never gets the API key"


def test_files_upload_path_streams_and_names_from_the_file(data, srv, monkeypatch, tmp_path):
    src = tmp_path / "r.pdf"
    src.write_bytes(b"x" * 20)
    seen = {}

    def fake_put(url, *, content, headers, timeout):
        seen["body"] = b"".join(content)
        seen["headers"] = headers
        return httpx.Response(200)

    monkeypatch.setattr("flowpydisk.data_files.httpx.put", fake_put)
    srv.replies[:] = [
        httpx.Response(201, json={"file": FILE, "upload_url": "https://r2.invalid/p"}),
        httpx.Response(200, json=FILE),
    ]
    data.files.upload(WS, src)
    assert json.loads(srv.seen[-2].content) == {"name": "r.pdf", "size_bytes": 20, "content_type": "application/pdf"}
    assert seen["body"] == b"x" * 20 and seen["headers"]["Content-Length"] == "20"


def test_files_upload_refused_put_raises_and_does_not_complete(data, srv, monkeypatch):
    monkeypatch.setattr("flowpydisk.data_files.httpx.put", lambda *a, **k: httpx.Response(403))
    srv.replies[:] = [httpx.Response(201, json={"file": FILE, "upload_url": "https://r2.invalid/p"})]
    with pytest.raises(FlowpyDiskError) as err:
        data.files.upload(WS, b"abc", name="a.bin")
    assert err.value.status == 403
    assert all(not r.url.path.endswith("/complete") for r in srv.seen)


def _replacing(srv, monkeypatch, **replacement):
    """The replies to one replace call, and the PUTs it made."""
    puts = []

    def fake_put(url, *, content, headers, timeout):
        puts.append((url, content if isinstance(content, bytes) else b"".join(content), headers))
        return httpx.Response(200)

    monkeypatch.setattr("flowpydisk.data_files.httpx.put", fake_put)
    new = {"id": "rep-1", "size_bytes": 3, "created_at": "2026-12-28T00:00:00Z", **replacement}
    ticket = {"file": FILE, "replacement": new, "upload_url": "https://r2.invalid/x?sig=1", "note": "n"}
    srv.replies[:] = [httpx.Response(201, json=ticket), httpx.Response(200, json={"file": FILE, "replaced": True})]
    return puts


def test_files_replace_does_begin_put_complete(data, srv, monkeypatch):
    puts = _replacing(srv, monkeypatch, content_type="text/plain")
    assert data.files.replace(WS, FID, b"new", if_version=3, name="b.txt") == {"file": FILE, "replaced": True}
    begin, done = srv.seen[-2:]
    assert (begin.method, begin.url.path) == ("POST", f"{F}/{FID}/replace")
    # Bytes say nothing of a type, so the file's own stays, and the reply names it.
    assert json.loads(begin.content) == {"size_bytes": 3, "name": "b.txt", "if_version": 3}
    assert (done.method, done.url.path) == ("POST", f"{F}/{FID}/replace/complete")
    assert json.loads(done.content) == {"replacement_id": "rep-1"}
    headers = {"Content-Type": "text/plain", "Content-Length": "3"}
    assert puts == [("https://r2.invalid/x?sig=1", b"new", headers)], "and never the API key"


def test_files_replace_from_a_path_sends_its_type_and_not_its_name(data, srv, monkeypatch, tmp_path):
    """The reply leaves the type out when the scope does not show the file, so the PUT uses the one that was sent."""
    src = tmp_path / "v2.pdf"
    src.write_bytes(b"pdf")
    puts = _replacing(srv, monkeypatch)
    data.files.replace(WS, FID, src)
    assert json.loads(srv.seen[-2].content) == {"size_bytes": 3, "content_type": "application/pdf"}
    assert puts[0][1:] == (b"pdf", {"Content-Type": "application/pdf", "Content-Length": "3"})


def test_files_replace_with_a_refused_put_completes_nothing(data, srv, monkeypatch):
    _replacing(srv, monkeypatch)
    monkeypatch.setattr("flowpydisk.data_files.httpx.put", lambda *a, **k: httpx.Response(403))
    with pytest.raises(FlowpyDiskError):
        data.files.replace(WS, FID, b"new")
    assert srv.last.url.path == f"{F}/{FID}/replace"


def test_browser_keys(data, srv):
    base = f"/data/v1/workspaces/{WS}/browser-keys"
    scope = {"boundary": ["account:42"], "visible_to": ["user:7"]}
    srv.reply(201, {"id": "b-1", "key": "fdd_browser_x"})
    made = data.browser_keys.create(WS, ["https://app.example.com"], scope=scope, expires_in=300)
    assert made["key"] == "fdd_browser_x"
    assert (srv.last.method, srv.last.url.path) == ("POST", base)
    assert srv.body() == {"origins": ["https://app.example.com"], "scope": scope, "expires_in": 300}
    data.browser_keys.create(WS, ["https://a.example"], whole_workspace=True)
    assert srv.body() == {"origins": ["https://a.example"], "whole_workspace": True}
    srv.reply(204)
    assert data.browser_keys.delete(WS, "b-1") is None
    assert (srv.last.method, srv.last.url.path) == ("DELETE", f"{base}/b-1")


def test_files_upload_bytes_need_a_name(data):
    with pytest.raises(ValueError):
        data.files.upload(WS, b"abc")


# ---- backups of deleted workspaces ---------------------------------------------------------------------

BID = "33333333-3333-4333-8333-333333333333"
B = f"/data/v1/workspaces/{WS}/backups"


def test_backups_list_all_and_per_workspace(data, srv):
    srv.reply(200, {"results": [], "count": 0})
    assert data.backups.list_all() == {"results": [], "count": 0}
    assert (srv.last.method, srv.last.url.path) == ("GET", "/data/v1/backups")
    data.backups.list(WS)
    assert (srv.last.method, srv.last.url.path) == ("GET", B)


def test_backups_get_and_download_link(data, srv):
    srv.reply(200, {"id": BID, "status": "done"})
    assert data.backups.get(WS, BID)["status"] == "done"
    assert (srv.last.method, srv.last.url.path) == ("GET", f"{B}/{BID}")
    srv.reply(200, {"url": "https://x.invalid/z", "expires_in": 300})
    assert data.backups.download_link(WS, BID)["expires_in"] == 300
    assert (srv.last.method, srv.last.url.path) == ("POST", f"{B}/{BID}/download-link")


def test_backups_ids_are_escaped_into_one_segment(data, srv):
    srv.reply(404, {"code": "not_found", "detail": "x"})
    with pytest.raises(NotFound):
        data.backups.get(WS, "../x")
    assert srv.last.url.raw_path.decode() == f"{B}/..%2Fx"


def test_backup_not_available_is_a_flowpydisk_error(data, srv):
    srv.reply(409, {"code": "backup_not_available", "detail": "not finished"})
    with pytest.raises(FlowpyDiskError) as err:
        data.backups.download_link(WS, BID)
    assert err.value.status == 409 or "409" in str(err.value)


# -- Idempotency-Key (M8972) ---------------------------------------------


def _keyed(srv, monkeypatch, call):
    """Two 503s then a 201: a keyed create is retried with the same key each time."""
    monkeypatch.setattr("flowpydisk._client.time.sleep", lambda s: None)
    c = Data(api_key=KEY, transport=httpx.MockTransport(srv), retries=2)
    srv.replies[:] = [
        httpx.Response(503, json={"code": "x"}),
        httpx.Response(503, json={"code": "x"}),
        httpx.Response(201, json={"ok": 1}),
    ]
    assert call(c) == {"ok": 1}
    keys = [r.headers.get("Idempotency-Key") for r in srv.seen]
    c.close()
    return keys


def test_a_keyed_record_create_is_retried_with_its_key(srv, monkeypatch):
    keys = _keyed(srv, monkeypatch, lambda c: c.records.create(WS, "orders", {"n": 1}, idempotency_key="k-1"))
    assert keys == ["k-1", "k-1", "k-1"]


def test_a_keyed_workspace_create_is_retried_with_its_key(srv, monkeypatch):
    keys = _keyed(srv, monkeypatch, lambda c: c.workspaces.create("w", idempotency_key="w-1"))
    assert keys == ["w-1", "w-1", "w-1"]


def test_a_keyed_batch_is_retried_with_its_key(srv, monkeypatch):
    keys = _keyed(srv, monkeypatch, lambda c: c.records.batch(WS, "orders", [], idempotency_key="b-1"))
    assert keys == ["b-1", "b-1", "b-1"]


def test_a_keyed_file_ticket_is_retried_with_its_key(srv, monkeypatch):
    keys = _keyed(srv, monkeypatch, lambda c: c.files.begin(WS, "a.txt", 3, idempotency_key="f-1"))
    assert keys == ["f-1", "f-1", "f-1"]


def test_without_a_key_no_header_is_sent(data, srv):
    data.records.create(WS, "orders", {})
    assert "Idempotency-Key" not in srv.last.headers


def test_workspace_set_indexing_sends_only_what_was_given(data, srv):
    data.workspaces.set_indexing(WS, enabled=True, types={"images": False, "documents": None})
    assert (srv.last.method, srv.last.url.path) == ("PATCH", f"/data/v1/workspaces/{WS}")
    assert srv.body() == {"indexing": {"enabled": True, "types": {"images": False, "documents": None}}}
    data.workspaces.set_indexing(WS, enabled=False)
    assert srv.body() == {"indexing": {"enabled": False}}


def test_files_index_forget_and_bulk(data, srv):
    data.files.index(WS, FID)
    assert (srv.last.method, srv.last.url.path) == ("POST", f"{F}/{FID}/index")
    data.files.forget_index(WS, FID)
    assert (srv.last.method, srv.last.url.path) == ("DELETE", f"{F}/{FID}/index")
    data.workspaces.index(WS, [FID, "x"])
    assert (srv.last.method, srv.last.url.path, srv.body()) == (
        "POST",
        f"/data/v1/workspaces/{WS}/index",
        {"file_ids": [FID, "x"]},
    )


def test_files_update_index_can_be_true_false_or_null_and_is_left_out_by_default(data, srv):
    data.files.update(WS, FID, name="n")
    assert "index" not in srv.body()
    data.files.update(WS, FID, index=None)
    assert srv.body() == {"index": None}
    data.files.update(WS, FID, index=True)
    assert srv.body() == {"index": True}


# -- indexing and search (plan 22) --------------------------------------


def test_collection_put_sends_index_only_when_given(data, srv):
    data.collections.put(WS, "orders", "store", index={"enabled": True, "fields": ["a"]})
    assert srv.body() == {"mode": "store", "index": {"enabled": True, "fields": ["a"]}}


def test_collection_set_index_sends_only_what_was_given(data, srv):
    data.collections.set_index(WS, "orders", enabled=True)
    assert (srv.last.method, srv.last.url.path, srv.body()) == (
        "PATCH",
        f"/data/v1/workspaces/{WS}/collections/orders",
        {"index": {"enabled": True}},
    )
    data.collections.set_index(WS, "orders", fields=["a", "b.c"], title_field=None)
    assert srv.body() == {"index": {"fields": ["a", "b.c"], "title_field": None}}


def test_collection_index_ids_and_all(data, srv):
    data.collections.index(WS, "orders", external_ids=["a", "b"])
    assert (srv.last.method, srv.last.url.path, srv.body()) == (
        "POST",
        f"/data/v1/workspaces/{WS}/collections/orders/index",
        {"external_ids": ["a", "b"]},
    )
    data.collections.index(WS, "orders", all=True)
    assert srv.body() == {"all": True}


def test_index_status(data, srv):
    data.workspaces.index_status(WS)
    assert (srv.last.method, srv.last.url.path) == ("GET", f"/data/v1/workspaces/{WS}/index")


def test_search_sends_only_what_was_given(data, srv):
    data.search(WS, "fox")
    assert (srv.last.method, srv.last.url.path, srv.body()) == (
        "POST",
        f"/data/v1/workspaces/{WS}/search",
        {"query": "fox"},
    )
    data.search(WS, "fox", mode="keyword", limit=5, kinds=["record"], collections=["notes"], file_ids=["f1"])
    assert srv.body() == {
        "query": "fox",
        "mode": "keyword",
        "limit": 5,
        "filter": {"kinds": ["record"], "collections": ["notes"], "file_ids": ["f1"]},
    }
    data.search(WS, "fox", full_text=True)
    assert srv.body() == {"query": "fox", "full_text": True}
    data.search(WS, "fox", full_text=False)
    assert srv.body() == {"query": "fox", "full_text": False}
    data.search(WS, "fox", idempotency_key="k1")
    assert srv.last.headers["Idempotency-Key"] == "k1"


def test_search_sends_tags_and_links_only_when_given(data, srv):
    near = {"item": {"file_id": "f1"}, "steps": 2}
    data.search(WS, "fox", tags=["a"], linked_to=near, include_links=True)
    assert json.loads(srv.last.content) == {
        "query": "fox",
        "include_links": True,
        "filter": {"tags": ["a"], "linked_to": near},
    }
    data.memories.search(WS, "fox", tags=["a"], sources=["crm"], linked_to=near, include_links=False)
    assert json.loads(srv.last.content) == {
        "query": "fox",
        "include_links": False,
        "filter": {"tags": ["a"], "sources": ["crm"], "linked_to": near},
    }


def test_search_sends_min_score_only_when_given(data, srv):
    data.search(WS, "fox")
    assert "min_score" not in srv.body()
    data.search(WS, "fox", min_score=0.45)
    assert srv.body() == {"query": "fox", "min_score": 0.45}
    data.search(WS, "fox", min_score=0)
    assert srv.body() == {"query": "fox", "min_score": 0}


def test_memories_search_sends_min_score_only_when_given(data, srv):
    data.memories.search(WS, "x")
    assert "min_score" not in srv.body()
    data.memories.search(WS, "x", min_score=0.45)
    assert srv.body() == {"query": "x", "min_score": 0.45}


def test_search_sends_include_facts_facts_limit_and_fold_only_when_given(data, srv):
    """M8991: facts and passages in one call, M8990: fold."""
    data.search(WS, "fox")
    assert srv.body() == {"query": "fox"}
    data.search(WS, "fox", include_facts=True, facts_limit=5, fold=False)
    assert srv.body() == {"query": "fox", "include_facts": True, "facts_limit": 5, "fold": False}
    data.search(WS, "fox", include_facts=False)
    assert srv.body() == {"query": "fox", "include_facts": False}


def test_memories_search_sends_fold_only_when_given(data, srv):
    data.memories.search(WS, "x")
    assert "fold" not in srv.body()
    data.memories.search(WS, "x", fold=False)
    assert srv.body() == {"query": "x", "fold": False}
    data.memories.search(WS, "x", fold=True)
    assert srv.body() == {"query": "x", "fold": True}


# -- facts (memories) ---------------------------------------------------


def test_set_facts_patches_the_top_level_switch(data, srv):
    data.workspaces.set_facts(WS, True)
    assert srv.last.method == "PATCH" and path(srv) == f"/data/v1/workspaces/{WS}"
    assert srv.body() == {"facts_enabled": True}
    data.workspaces.set_facts(WS, False)
    assert srv.body() == {"facts_enabled": False}


def test_memories_list_sends_only_what_was_given(data, srv):
    data.memories.list(WS)
    assert srv.last.method == "GET" and path(srv) == f"/data/v1/workspaces/{WS}/memories"
    data.memories.list(WS, limit=5, cursor="c1", item_id="i1", file_id="f1", include_superseded=True)
    q = dict(srv.last.url.params)
    assert q == {"limit": "5", "cursor": "c1", "item_id": "i1", "file_id": "f1", "include_superseded": "true"}
    data.memories.list(WS, include_superseded=False)
    assert dict(srv.last.url.params) == {"include_superseded": "false"}


def test_memories_iter_follows_next_cursor(data, srv):
    srv.replies[:] = [
        httpx.Response(200, json={"results": [{"id": "a"}, {"id": "b"}], "next_cursor": "c2", "has_more": True}),
        httpx.Response(200, json={"results": [{"id": "c"}], "next_cursor": None, "has_more": False}),
    ]
    assert [f["id"] for f in data.memories.iter(WS, limit=2)] == ["a", "b", "c"]
    assert dict(srv.last.url.params) == {"limit": "2", "cursor": "c2"}


def test_memories_get_by_id(data, srv):
    data.memories.get(WS, "f-1")
    assert srv.last.method == "GET" and path(srv) == f"/data/v1/workspaces/{WS}/memories/f-1"


def test_memories_update_sends_only_what_was_given(data, srv):
    data.memories.update(WS, "f-1", statement="new")
    assert srv.last.method == "PATCH" and path(srv) == f"/data/v1/workspaces/{WS}/memories/f-1"
    assert srv.body() == {"statement": "new"}
    data.memories.update(WS, "f-1", subject="s", valid_from="2026-03-01")
    assert srv.body() == {"subject": "s", "valid_from": "2026-03-01"}


def test_memories_update_clears_a_date_with_none_and_sends_a_datetime_as_iso(data, srv):
    data.memories.update(WS, "f-1", valid_from=None, valid_to=datetime(2026, 4, 1, 10, 0, tzinfo=UTC))
    assert srv.body() == {"valid_from": None, "valid_to": "2026-04-01T10:00:00+00:00"}


def test_memories_update_not_current_is_a_409_with_the_current_id(data, srv):
    srv.reply(409, {"code": "fact_not_current", "detail": "Edit the current version.", "current_id": "f-2"})
    with pytest.raises(FlowpyDiskError) as err:
        data.memories.update(WS, "f-1", statement="x")
    assert err.value.status == 409 and err.value.code == "fact_not_current"
    assert err.value.response.json()["current_id"] == "f-2"


def test_memories_update_not_current_raises_the_typed_error_with_current_id(data, srv):
    srv.reply(409, {"code": "fact_not_current", "detail": "Edit the current version.", "current_id": "f-2"})
    with pytest.raises(FactNotCurrentError) as err:
        data.memories.update(WS, "f-1", statement="x")
    assert isinstance(err.value, FlowpyDiskError)
    assert err.value.current_id == "f-2" and err.value.status == 409 and err.value.code == "fact_not_current"


def test_a_fact_not_current_reply_without_an_id_has_current_id_none(data, srv):
    srv.reply(409, {"code": "fact_not_current", "detail": "x"})
    with pytest.raises(FactNotCurrentError) as err:
        data.memories.update(WS, "f-1", statement="x")
    assert err.value.current_id is None


def test_fact_not_current_error_is_exported_from_the_package():
    import flowpydisk

    assert "FactNotCurrentError" in flowpydisk.__all__ and flowpydisk.FactNotCurrentError is FactNotCurrentError


def test_memories_delete_sends_a_delete_and_a_second_is_not_found(data, srv):
    srv.reply(204)
    assert data.memories.delete(WS, "f-1") is None
    assert srv.last.method == "DELETE" and path(srv) == f"/data/v1/workspaces/{WS}/memories/f-1"
    srv.reply(404, {"code": "not_found", "detail": "No such fact."})
    with pytest.raises(NotFound):
        data.memories.delete(WS, "f-1")


def test_memories_search_sends_only_what_was_given(data, srv):
    data.memories.search(WS, "renews")
    assert srv.last.method == "POST" and path(srv) == f"/data/v1/workspaces/{WS}/memories/search"
    assert srv.body() == {"query": "renews"}
    data.memories.search(
        WS, "x", mode="keyword", limit=3, kinds=["record"], collections=["n"], file_ids=["f"], include_superseded=True
    )
    assert srv.body() == {
        "query": "x",
        "mode": "keyword",
        "limit": 3,
        "include_superseded": True,
        "filter": {"kinds": ["record"], "collections": ["n"], "file_ids": ["f"]},
    }
    data.memories.search(WS, "x", idempotency_key="k1")
    assert srv.last.headers["idempotency-key"] == "k1"


def test_memories_extract_sends_the_names(data, srv):
    data.memories.extract(WS, file_ids=["f1"])
    assert srv.last.method == "POST" and path(srv) == f"/data/v1/workspaces/{WS}/memories/extract"
    assert srv.body() == {"file_ids": ["f1"]}
    data.memories.extract(WS, collection="notes", external_ids=["r1"], idempotency_key="k")
    assert srv.body() == {"collection": "notes", "external_ids": ["r1"]}
    assert srv.last.headers["idempotency-key"] == "k"


def test_a_facts_off_refusal_is_an_error_with_its_code(data, srv):
    srv.reply(409, {"code": "facts_off", "detail": "Facts are off for this workspace."})
    with pytest.raises(FlowpyDiskError) as err:
        data.memories.extract(WS, file_ids=["f1"])
    assert err.value.status == 409 and err.value.code == "facts_off"


# -- scopes, links, jobs (graph design section 12) -----------------------

READER = {"boundary": ["account:42"], "visible_to": ["user:7"]}
SCOPE = {"boundary": "account:42", "visible_to": ["user:7"]}
ORDER = {"collection": "orders", "external_id": "o-1"}


def _body(srv):
    return json.loads(srv.last.content)


def test_a_reader_names_itself_inside_a_workspace_only(data, srv):
    mine = data.as_reader(boundary="account:42", visible_to=["user:7"])
    for call in (
        lambda: mine.search(WS, "q"),
        lambda: mine.files.list(WS),
        lambda: mine.records.get(WS, "orders", "o-1"),
        lambda: mine.memories.search(WS, "q"),
        lambda: mine.links.follow(WS, ORDER),
    ):
        call()
        assert json.loads(srv.last.headers["x-data-scope"]) == READER
    mine.workspaces.get(WS)
    assert "x-data-scope" not in srv.last.headers
    mine.me()
    assert "x-data-scope" not in srv.last.headers
    data.search(WS, "q")
    assert "x-data-scope" not in srv.last.headers


def test_a_reader_keeps_the_idempotency_key_and_sends_ascii(data, srv):
    data.as_reader(visible_to="équipe").records.create(WS, "orders", {}, idempotency_key="k")
    assert srv.last.headers["idempotency-key"] == "k"
    assert srv.last.headers["x-data-scope"].isascii()
    assert json.loads(srv.last.headers["x-data-scope"]) == {"visible_to": ["équipe"]}


def test_a_reader_of_everything_and_the_refused_mixes(data, srv):
    data.as_reader(all=True).files.list(WS)
    assert json.loads(srv.last.headers["x-data-scope"]) == {"all": True}
    with pytest.raises(ValueError):
        data.as_reader()
    with pytest.raises(ValueError):
        data.as_reader(all=True, boundary="account:42")


def test_a_reader_without_a_label_is_refused_not_dropped(data, srv):
    """The API refuses an empty list (M9203), so it is said here, and never quietly widened."""
    for named in (
        {"boundary": "account:42"},
        {"boundary": "account:42", "visible_to": []},
        {"boundary": [], "visible_to": "user:7"},
    ):
        with pytest.raises(ValueError):
            data.as_reader(**named)
    data.as_reader(visible_to="user:7").files.list(WS)
    assert json.loads(srv.last.headers["x-data-scope"]) == {"visible_to": ["user:7"]}


def test_items_carry_their_scope(data, srv):
    data.records.put(WS, "orders", "o-1", {}, scope=SCOPE)
    assert _body(srv) == {"data": {}, "scope": SCOPE}
    data.records.create(WS, "orders", {}, scope=SCOPE)
    assert _body(srv)["scope"] == SCOPE
    data.files.begin(WS, "a.txt", 1, scope=SCOPE)
    assert _body(srv)["scope"] == SCOPE
    data.files.update(WS, "f", scope=SCOPE)
    assert _body(srv) == {"scope": SCOPE}


def test_upload_returns_the_file_it_made_when_complete_withholds_it(data, monkeypatch):
    from flowpydisk import data_files

    monkeypatch.setattr(data_files.httpx, "put", lambda *a, **kw: httpx.Response(200))
    began = {"id": "f", "name": "a.txt", "status": "pending", "scope": SCOPE}
    monkeypatch.setattr(data.files, "begin", lambda *a, **kw: {"file": began, "upload_url": "https://s.example/x"})
    monkeypatch.setattr(data.files, "complete", lambda *a: {"id": "f", "status": "ready", "content_withheld": True})
    assert data.files.upload(WS, b"x", name="a.txt") == {**began, "status": "ready"}


def test_workspace_settings(data, srv):
    data.workspaces.create("A", scopes="required")
    assert _body(srv) == {"label": "A", "scopes": "required"}
    data.workspaces.require_scopes(WS)
    assert srv.last.method == "PATCH" and _body(srv) == {"scopes": "required"}
    data.workspaces.set_links(WS, types=[], similar=True)
    assert _body(srv) == {"links": {"types": [], "similar": True}}
    data.workspaces.set_descriptions(WS, images=False)
    assert _body(srv) == {"descriptions": {"images": False}}


def test_a_fact_is_written(data, srv):
    data.memories.create(WS, "Acme", "Acme pays late.", valid_from=datetime(2026, 1, 2, tzinfo=UTC), items=[ORDER])
    assert srv.last.method == "POST" and srv.last.url.path == f"/data/v1/workspaces/{WS}/memories"
    assert _body(srv) == {
        "subject": "Acme",
        "statement": "Acme pays late.",
        "valid_from": "2026-01-02T00:00:00+00:00",
        "items": [ORDER],
    }


def test_a_facts_date_precision(data, srv):
    """M8498: sent when given, None clears it on an edit."""
    data.memories.create(WS, "Acme", "Acme pays late.", valid_from="2026-01-01", date_precision="year")
    assert _body(srv)["date_precision"] == "year"
    data.memories.update(WS, "f-1", date_precision="month")
    assert _body(srv) == {"date_precision": "month"}
    data.memories.update(WS, "f-1", date_precision=None)
    assert _body(srv) == {"date_precision": None}
    data.memories.update(WS, "f-1", subject="s")
    assert _body(srv) == {"subject": "s"}


def test_links(data, srv):
    base = f"/data/v1/workspaces/{WS}/links"
    data.links.create(WS, ORDER, {"file_id": "f"}, "about", version=3)
    assert (srv.last.method, srv.last.url.path) == ("POST", base)
    assert _body(srv) == {"from": ORDER, "to": {"file_id": "f"}, "type": "about", "version": 3}
    data.links.batch(WS, [{"from": ORDER}])
    assert srv.last.url.path == f"{base}/batch" and _body(srv) == {"links": [{"from": ORDER}]}
    data.links.list(WS, ORDER, types=["a", "b"], limit=5)
    assert srv.last.url.path == base and srv.last.url.params.get_list("type") == ["a", "b"]
    assert srv.last.url.params["external_id"] == "o-1" and srv.last.url.params["limit"] == "5"
    data.links.follow(WS, ORDER, steps=2)
    assert srv.last.url.path == f"{base}/follow" and _body(srv) == {"from": ORDER, "steps": 2}
    data.links.get(WS, "l")
    assert (srv.last.method, srv.last.url.path) == ("GET", f"{base}/l")
    data.links.delete(WS, "l")
    assert (srv.last.method, srv.last.url.path) == ("DELETE", f"{base}/l")


def test_describe_sends_only_what_was_given(data, srv):
    data.workspaces.describe(WS, collection="orders", estimate_only=True, idempotency_key="k1")
    assert (srv.last.method, srv.last.url.path) == ("POST", f"/data/v1/workspaces/{WS}/describe")
    assert json.loads(srv.last.content) == {"collection": "orders", "estimate_only": True}
    assert srv.last.headers["Idempotency-Key"] == "k1"
    data.workspaces.describe(WS, all=True, accept_estimate=True)
    assert json.loads(srv.last.content) == {"all": True, "accept_estimate": True}


def test_usage_of_a_workspace_by_boundary(data, srv):
    data.usage(workspace_id=WS, by_boundary=True)
    assert dict(srv.last.url.params) == {"workspace_id": WS, "group_by": "boundary"}
    data.usage()
    assert not srv.last.url.params


def test_erase_names_one_thing_twice(data, srv):
    data.workspaces.erase(WS, boundary="account:42", confirm="account:42")
    assert (srv.last.method, srv.last.url.path) == ("POST", f"/data/v1/workspaces/{WS}/erase")
    assert json.loads(srv.last.content) == {"boundary": "account:42", "confirm": "account:42"}
    data.workspaces.erase(WS, label="user:7", confirm="user:7")
    assert json.loads(srv.last.content) == {"label": "user:7", "confirm": "user:7"}
    for named in ({}, {"boundary": "a", "label": "b"}):
        with pytest.raises(ValueError):
            data.workspaces.erase(WS, confirm="a", **named)


def test_waiting_for_a_job(data, srv, monkeypatch):
    monkeypatch.setattr("flowpydisk.data_jobs.time.sleep", lambda s: None)
    srv.replies[:] = [
        httpx.Response(200, json={"id": "j", "state": s}) for s in ("pending", "running", "needs_credits")
    ]
    assert data.jobs.wait(WS, "j")["state"] == "needs_credits"
    srv.replies[:] = [httpx.Response(200, json={"id": "j", "state": "running"})]
    with pytest.raises(FlowpyDiskError) as err:
        data.jobs.wait(WS, "j", timeout=0)
    assert err.value.code == "job_not_finished" and err.value.detail["state"] == "running"
    data.jobs.list(WS, limit=2)
    assert srv.last.url.path == f"/data/v1/workspaces/{WS}/jobs" and srv.last.url.params["limit"] == "2"


def test_webhooks_are_read(data, srv):
    root = f"/data/v1/workspaces/{WS}/webhooks"
    data.webhooks.list(WS)
    assert (srv.last.method, srv.last.url.path) == ("GET", root)
    data.webhooks.get(WS, "a/b")
    assert srv.last.url.raw_path.decode() == f"{root}/a%2Fb"
    data.webhooks.deliveries(WS, "h")
    assert (srv.last.url.path, str(srv.last.url.query, "ascii")) == (f"{root}/h/deliveries", "")
    data.webhooks.deliveries(WS, "h", status="failed", limit=2, cursor="c")
    assert dict(srv.last.url.params) == {"status": "failed", "limit": "2", "cursor": "c"}


def test_the_signature_example_of_the_data_api_guide():
    v1 = "11bf4466ea17c3df3fd743af0b435368e16b7a05eb8eced85e8c4670767bdec5"
    for header in (
        f"t=1700000000,v1={v1}",
        f"t=1700000000,v1={'0' * 64},v1={v1}",
    ):  # one secret, and two after a rotation
        assert verify_webhook("whsec_test", header, b'{"id":"1"}', now=1700000010)
        assert not verify_webhook("whsec_test", header, b'{"id":"2"}', now=1700000010)
        assert not verify_webhook("whsec_test", header, b'{"id":"1"}', now=1700000301)
