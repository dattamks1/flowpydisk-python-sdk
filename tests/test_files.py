"""`files.upload()`, over a real socket, on both transports.

The API keeps this as three or more calls and each of them can go wrong in a
way the next one cannot see. So these assert on the CONVERSATION, not on the
return value: which requests were made, in which order, with which bodies. A
test that only checked "a File came back" would pass against an implementation
that uploaded the wrong bytes.

Same server-in-a-thread as `test_transport.py`, extended to speak the upload
endpoints and to stand in for the storage host the presigned URLs point at -
which is itself part of the point: the presigned PUT must NOT carry our
`Authorization` header, and only a real request can show that.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from flowpydisk import FlowpyDisk, FlowpyDiskError, LimitExceeded

LIMITS = {
    "max_file_bytes": 1000,
    "multipart_threshold_bytes": 100,
    "part_size_bytes": 20,
    "max_parts": 10000,
    "single_put_max_bytes": 100,
    "resume_window_hours": 24,
}

SEEN: list[dict] = []
#: Status to answer each part PUT with, popped in order; 200 once empty. Lets a
#: test make part 2 fail without touching the rest of the flow.
PART_STATUS: list[int] = []
#: Non-empty to make the stub answer with a RELATIVE presigned path, the way a
#: dev backend does, instead of an absolute URL the way R2 does.
RELATIVE: list[bool] = []
#: Status to answer each request for a part's link, and each complete, with. Popped in order, 200 once empty.
LINK_STATUS: list[int] = []
COMPLETE_STATUS: list[int] = []
STATE: dict = {}


class Handler(BaseHTTPRequestHandler):
    def _read(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _send(self, status: int, body: object = None, **headers: str) -> None:
        payload = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        if payload:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_GET(self) -> None:
        SEEN.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
        if self.path.endswith("/upload-limits"):
            return self._send(200, LIMITS)
        return self._send(404, {"code": "not_found"})

    def do_PUT(self) -> None:
        """The storage host. Presigned URLs land here."""
        body = self._read()
        SEEN.append({"method": "PUT", "path": self.path, "body": body, "headers": dict(self.headers)})
        STATE.setdefault("bytes", bytearray()).extend(body)
        status = PART_STATUS.pop(0) if PART_STATUS else 200
        if status >= 400:
            return self._send(status, {"detail": "no"})
        # A real part PUT answers with an ETag, and the client cannot complete
        # without one.
        return self._send(200, None, ETag=f'"etag-{len(SEEN)}"')

    def do_POST(self) -> None:
        body = json.loads(self._read() or b"{}")
        SEEN.append({"method": "POST", "path": self.path, "body": body, "if_match": self.headers.get("If-Match")})
        base = f"http://127.0.0.1:{self.server.server_address[1]}"

        if self.path.endswith("/storage/uploads"):
            started = {"file": {"id": "file-1", "name": body["name"]}, "reservation_id": "r1"}
            if body.get("multipart"):  # opt in, as on the server: it never picks parts by itself
                started |= {"upload_id": "u1", "part_size": LIMITS["part_size_bytes"]}
            else:
                where = "/api/v1/storage/_dev/blob/abc" if RELATIVE else f"{base}/blob/single"
                started |= {"upload": {"url": where, "object_key": "k"}}
            return self._send(201, started)
        if self.path.endswith("/content/upload"):
            started = {"file": {"id": "file-9"}, "reservation_id": "r2"}
            if body.get("multipart"):
                started |= {"upload_id": "u2", "part_size": LIMITS["part_size_bytes"], "object_key": "k"}
            else:
                started |= {"upload": {"url": f"{base}/blob/replace", "object_key": "k"}}
            return self._send(201, started)
        if "/content/" in self.path and body.get("object_key") != "k":
            return self._send(400, {"code": "object_key_required"})
        if self.path.endswith("/parts"):
            if LINK_STATUS and (status := LINK_STATUS.pop(0)) >= 400:
                return self._send(status, {"code": "no_link"}, **({"Retry-After": "7"} if status == 429 else {}))
            n = body["part_number"]
            return self._send(200, {"url": f"{base}/blob/part-{n}?link={len(SEEN)}", "part_number": n})
        if self.path.endswith("/complete"):
            SEEN[-1]["key"] = self.headers.get("Idempotency-Key")
            if COMPLETE_STATUS and (status := COMPLETE_STATUS.pop(0)) >= 400:
                return self._send(status)
            STATE["completed_with"] = body
            return self._send(200, {"id": "file-1", "name": "done"})
        if self.path.endswith("/abort"):
            STATE["aborted"] = True
            return self._send(200, {})
        return self._send(404, {"code": "not_found"})

    def log_message(self, *a: object) -> None:
        """Quiet; the default writes an access log to stderr."""


@pytest.fixture
def client():
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    SEEN.clear()
    PART_STATUS.clear()
    RELATIVE.clear()
    LINK_STATUS.clear()
    COMPLETE_STATUS.clear()
    STATE.clear()
    with FlowpyDisk(api_key="fd_test", base_url=f"http://127.0.0.1:{httpd.server_address[1]}") as c:
        yield c
    httpd.shutdown()
    httpd.server_close()


def a_file(tmp_path, size: int, name: str = "f.bin"):
    path = tmp_path / name
    path.write_bytes(bytes(range(256)) * (size // 256) + b"x" * (size % 256))
    return path


def posts(suffix: str) -> list[dict]:
    return [s for s in SEEN if s["method"] == "POST" and s["path"].endswith(suffix)]


# -- the small file: one PUT ----------------------------------------------


def test_a_small_file_goes_in_one_put(client, tmp_path):
    src = a_file(tmp_path, 50)  # under the advertised 100-byte threshold
    client.files.upload(src)

    assert len(posts("/storage/uploads")) == 1
    puts = [s for s in SEEN if s["method"] == "PUT"]
    assert len(puts) == 1
    assert puts[0]["body"] == src.read_bytes(), "the bytes on the wire are the file"
    assert STATE["completed_with"] == {}, "a single-PUT completion carries no parts"


def test_an_absolute_presigned_put_does_not_carry_the_api_key(client, tmp_path):
    """An absolute URL is R2's, signed into the URL itself.

    Sending `Authorization: Bearer fd_…` with it hands a third party an API
    key. Only a real request can show this - a mocked transport would assert
    about whatever the mock was told.
    """
    client.files.upload(a_file(tmp_path, 50))
    put = next(s for s in SEEN if s["method"] == "PUT")
    assert "Authorization" not in put["headers"]


def test_a_RELATIVE_presigned_put_is_resolved_and_DOES_carry_the_key(client, tmp_path):
    """The other half of the rule, and the half the first version got wrong.

    A dev backend answers with a PATH - `/api/v1/storage/_dev/blob/…` - which
    is same-origin and needs the Bearer header like any other call, and cannot
    be requested at all without a host. Sent bare, httpx refuses it outright:
    *"Request URL is missing an 'http://' or 'https://' protocol."*

    `mcp/flowpy_mcp/client.py` has carried this rule since it was written. The
    SDK shipped the "never send the key" half only, every test passed, and it
    was the QUICKSTART - run against a real server for the first time - that
    found it. Findings register M230.
    """
    RELATIVE.append(True)
    client.files.upload(a_file(tmp_path, 50))

    put = next(s for s in SEEN if s["method"] == "PUT")
    assert put["path"].startswith("/api/v1/storage/_dev/blob/"), put["path"]
    assert put["headers"]["Authorization"] == "Bearer fd_test"


# -- the large file: parts -------------------------------------------------


def test_a_large_file_is_split_into_parts_and_completed_with_their_etags(client, tmp_path):
    src = a_file(tmp_path, 110)  # over the threshold; 20-byte parts -> 6 parts
    client.files.upload(src)

    puts = [s for s in SEEN if s["method"] == "PUT"]
    assert len(puts) == 6
    assert b"".join(p["body"] for p in puts) == src.read_bytes(), "reassembled, the parts are the file"

    parts = STATE["completed_with"]["parts"]
    assert [p["part_number"] for p in parts] == [1, 2, 3, 4, 5, 6], "numbered from 1, contiguous"
    assert all(p["etag"] for p in parts), "every part carries the etag its PUT returned"


def test_the_transport_comes_from_the_servers_threshold_not_a_local_constant(client, tmp_path):
    """101 bytes against an advertised 100-byte threshold is multipart.

    The number is the server's, fetched at upload time. A client with its own
    copy is wrong the day the setting changes - which is the whole reason the
    uploads programme made it a setting and advertised it.
    """
    client.files.upload(a_file(tmp_path, 101))
    assert posts("/parts"), "just over the advertised threshold must be resumable"

    SEEN.clear()
    STATE.clear()
    client.files.upload(a_file(tmp_path, 99, "small.bin"))
    assert not posts("/parts"), "just under it must be a single PUT"


def test_a_part_that_fails_is_retried_and_the_upload_survives(client, tmp_path):
    PART_STATUS.extend([500])  # part 1 fails once, then everything succeeds
    client.files.upload(a_file(tmp_path, 110))

    puts = [s for s in SEEN if s["method"] == "PUT"]
    assert len(puts) == 7, "six parts plus one retry"
    assert not STATE.get("aborted")


def test_a_part_refused_for_good_is_not_retried(client, tmp_path):
    """400/404/413 on a part mean the presigned URL is wrong or the part is too
    big. Re-sending sends the same thing to the same place."""
    PART_STATUS.extend([413])
    with pytest.raises(FlowpyDiskError, match="retrying will not help"):
        client.files.upload(a_file(tmp_path, 110))
    assert len([s for s in SEEN if s["method"] == "PUT"]) == 1


# -- failure leaves nothing behind ----------------------------------------


def test_a_failed_upload_aborts_its_reservation(client, tmp_path):
    """Otherwise the sweep collects it eventually - and "eventually" is up to
    24 hours of somebody's quota held by an upload that failed in front of
    them."""
    PART_STATUS.extend([413])
    with pytest.raises(FlowpyDiskError):
        client.files.upload(a_file(tmp_path, 110))
    assert STATE.get("aborted") is True


def test_an_over_cap_file_is_refused_before_anything_is_reserved(client, tmp_path):
    """The server would refuse it too, but only after a round trip - and the
    caller would have to guess the reason from a 413."""
    with pytest.raises(LimitExceeded) as caught:
        client.files.upload(a_file(tmp_path, 1001))  # cap is 1000
    assert caught.value.code == "file_too_large"
    assert not posts("/storage/uploads"), "nothing was reserved"


# -- limits ----------------------------------------------------------------


def test_limits_are_fetched_once_per_client(client, tmp_path):
    client.files.upload(a_file(tmp_path, 10, "a.bin"))
    client.files.upload(a_file(tmp_path, 10, "b.bin"))
    fetches = [s for s in SEEN if s["method"] == "GET" and s["path"].endswith("/upload-limits")]
    assert len(fetches) == 1


def test_limits_can_be_refreshed_on_purpose(client):
    client.files.limits()
    client.files.limits(refresh=True)
    fetches = [s for s in SEEN if s["method"] == "GET" and s["path"].endswith("/upload-limits")]
    assert len(fetches) == 2


# -- replacing an existing file's content ----------------------------------


def test_replace_content_uses_the_content_endpoints_not_the_upload_ones(client, tmp_path):
    """A different set of endpoints for a different operation.

    `upload` creates a file; `replace_content` creates a VERSION of one that
    already exists. Folding them together behind a `file_id=` argument would
    make the difference between an accident and an edit a keyword argument.
    """
    src = a_file(tmp_path, 110)  # over the threshold, so it exercises parts too
    client.files.replace_content("file-9", src)

    assert posts("/content/upload"), "step 1 is the content endpoint"
    assert not posts("/storage/uploads"), "it must not start a NEW upload"
    assert [p["path"] for p in posts("/parts")] == ["/api/v1/storage/files/file-9/content/parts"] * 6, (
        "the parts go to the content parts endpoint, addressed by file id"
    )
    assert STATE["completed_with"]["parts"], "completed with the etags it collected"
    puts = [s for s in SEEN if s["method"] == "PUT"]
    assert b"".join(p["body"] for p in puts) == src.read_bytes()


def test_replace_content_refuses_an_over_cap_file_before_reserving(client, tmp_path):
    with pytest.raises(LimitExceeded):
        client.files.replace_content("file-9", a_file(tmp_path, 1001))
    assert not posts("/content/upload")


def test_replace_content_of_a_small_file_names_its_attempt(client, tmp_path):
    client.files.replace_content("file-9", a_file(tmp_path, 50))
    assert STATE["completed_with"] == {"object_key": "k"}
    assert not posts("/parts")


def test_replace_content_checks_the_version_at_both_ends(client, tmp_path):
    """The bytes are written by the last step, so the check rides there too."""
    client.files.replace_content("file-9", a_file(tmp_path, 50), if_match="abc")
    assert [s["if_match"] for s in posts("/content/upload") + posts("/content/complete")] == ['"abc"', '"abc"']
    assert "if_match" not in STATE["completed_with"]


def test_replace_content_without_a_version_sends_no_check(client, tmp_path):
    client.files.replace_content("file-9", a_file(tmp_path, 50))
    assert [s["if_match"] for s in posts("/content/upload") + posts("/content/complete")] == [None, None]


# -- a bad connection ------------------------------------------------------


@pytest.fixture
def waits(monkeypatch):
    waited: list[float] = []
    monkeypatch.setattr("flowpydisk.files.time.sleep", waited.append)
    return waited


@pytest.mark.parametrize("size", [50, 110])
def test_a_lost_answer_to_the_last_step_does_not_lose_the_upload(client, tmp_path, waits, size):
    COMPLETE_STATUS.extend([502, 504])
    assert client.files.upload(a_file(tmp_path, size))["id"] == "file-1"
    assert len(posts("/complete")) == 3 and not STATE.get("aborted")


@pytest.mark.parametrize("size", [50, 110])
def test_the_last_step_of_a_replacement_is_repeated_with_one_key(client, tmp_path, waits, size):
    """A second run of it is not safe on the server, so each repeat names the first."""
    COMPLETE_STATUS.extend([502])
    client.files.replace_content("file-9", a_file(tmp_path, size))
    first, second = posts("/complete")
    assert first["key"] and first["key"] == second["key"] and first["body"] == second["body"]


def test_a_refused_last_step_is_not_repeated(client, tmp_path, waits):
    COMPLETE_STATUS.extend([409])
    with pytest.raises(FlowpyDiskError):
        client.files.upload(a_file(tmp_path, 50))
    assert len(posts("/complete")) == 1 and STATE.get("aborted")


@pytest.mark.parametrize(("status", "waited"), [(500, 0.5), (503, 0.5), (429, 7.0)])
def test_a_refused_part_link_is_asked_for_again(client, tmp_path, waits, status, waited):
    LINK_STATUS.extend([200, 200, status])
    src = a_file(tmp_path, 110)
    client.files.upload(src)
    assert b"".join(s["body"] for s in SEEN if s["method"] == "PUT") == src.read_bytes()
    assert [p["body"]["part_number"] for p in posts("/parts")] == [1, 2, 3, 3, 4, 5, 6]
    assert waits == [waited] and not STATE.get("aborted")


def test_a_part_link_that_is_never_given_ends_the_upload_with_what_the_server_said(client, tmp_path, waits):
    LINK_STATUS.extend([503, 503, 503])
    with pytest.raises(FlowpyDiskError) as caught:
        client.files.upload(a_file(tmp_path, 110))
    assert (caught.value.status, caught.value.code) == (503, "no_link")
    assert len(posts("/parts")) == 3 and STATE.get("aborted") is True


def test_a_part_link_refused_for_good_is_asked_for_once(client, tmp_path, waits):
    LINK_STATUS.extend([402])
    with pytest.raises(LimitExceeded):
        client.files.upload(a_file(tmp_path, 110))
    assert len(posts("/parts")) == 1 and waits == []


def test_a_part_whose_link_expired_gets_a_new_one(client, tmp_path, waits):
    PART_STATUS.extend([403, 403])
    client.files.upload(a_file(tmp_path, 110))
    links = [s["path"] for s in SEEN if s["method"] == "PUT" and "/part-1?" in s["path"]]
    assert len(links) == len(set(links)) == 3
    assert waits == [0.5, 1.0]


def test_a_file_that_grows_while_it_is_sent_says_so(client, tmp_path, monkeypatch):
    src = a_file(tmp_path, 50)
    single_put = client.files._single_put

    def grown(upload, fh, size):
        with src.open("ab") as more:
            more.write(b"more")
        return single_put(upload, fh, size)

    monkeypatch.setattr(client.files, "_single_put", grown)
    with pytest.raises(FlowpyDiskError, match="changed while it was being uploaded") as caught:
        client.files.upload(src)
    assert caught.value.code == "file_changed" and STATE.get("aborted") is True
