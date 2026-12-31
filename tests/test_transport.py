"""The transport, against a real socket.

**Not a mock, deliberately.** Every assertion here goes over TCP to an HTTP
server running in a thread: real headers, real status codes, real bodies, real
retries. A mocked `httpx` client would prove that this module calls the
functions it calls, which is the assertion that stays green when the header
name is wrong.

It is also not the live instance. C2's row says "one end-to-end call against
the local instance", and `test_live.py` beside this is that - opt-in, and
**loud** when asked to run and unable to. This file is what the push gate runs
on every push, so it has to be hermetic and fast, and it is both: no Django, no
database, no network beyond loopback.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from flowpydisk import (
    AuthError,
    FlowpyDisk,
    FlowpyDiskError,
    InvalidRequest,
    LimitExceeded,
    NotFound,
    Throttled,
)

#: What the next request gets, set per test. A list so a test can queue several
#: and assert on a retry: the server pops one per request and repeats the last.
RESPONSES: list[tuple[int, object, dict]] = []
#: Every request the server saw, so a test can assert on headers and paths
#: rather than only on what came back.
SEEN: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    def _respond(self) -> None:
        SEEN.append(
            {
                "path": self.path,
                "method": self.command,
                "headers": dict(self.headers),
            }
        )
        status, body, headers = RESPONSES[0] if len(RESPONSES) == 1 else RESPONSES.pop(0)
        # Bytes go out as they are, under the Content-Type the test queued;
        # anything else is JSON.
        binary = isinstance(body, bytes)
        payload = b"" if body is None else body if binary else json.dumps(body).encode()
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        if payload:
            # A queued Content-Type is the answer's own; a JSON default is only
            # for a JSON body the test did not type. Sending both is two headers.
            if not binary and not any(k.lower() == "content_type" for k in headers):
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _respond

    def log_message(self, *a: object) -> None:
        """Silence. The default writes every request to stderr, which turns a
        quiet `pytest -q` into forty lines of access log."""


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    RESPONSES.clear()
    SEEN.clear()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def client(server):
    with FlowpyDisk(api_key="fd_test", base_url=server, retries=1) as c:
        yield c


def queue(status: int, body: object = None, **headers: str) -> None:
    RESPONSES.append((status, body, headers))


# -- the request that works ------------------------------------------------


def test_a_key_becomes_a_bearer_header_and_the_path_is_versioned(client):
    queue(200, {"results": []})
    client.get("storage/files")

    assert SEEN[0]["path"] == "/api/v1/storage/files"
    assert SEEN[0]["headers"]["Authorization"] == "Bearer fd_test"
    # The key names the space, so the client never sends Workspace-Id: the
    # server ignores it for every API key (M3762).
    assert "Workspace-Id" not in SEEN[0]["headers"]


def test_an_approved_delete_carries_its_approval(client):
    """A key that asks first sends the person's yes with the call."""
    queue(403, {"detail": "purge_file needs the approval of the person", "code": "approval_required"})
    with pytest.raises(AuthError) as refused:
        client.storage.purge_files("f1")
    assert refused.value.code == "approval_required"
    assert "Approval-Id" not in SEEN[0]["headers"]

    RESPONSES.clear()
    queue(204)
    client.storage.purge_files("f1", approval_id="ap-1")
    assert SEEN[1]["path"] == "/api/v1/storage/files/f1/purge"
    assert SEEN[1]["headers"]["Approval-Id"] == "ap-1"


def test_there_is_no_workspace_argument(server):
    """M3762: `workspace=` sent a header the server ignores for every API key,
    so a caller believed they acted in a workspace and acted in the key's own
    space. It is gone, and passing it is refused loudly rather than accepted
    and dropped."""
    with pytest.raises(TypeError, match="workspace"):
        FlowpyDisk(api_key="fd_test", base_url=server, workspace="ws-1")


def test_no_content_is_none_not_a_crash(client):
    queue(204)
    assert client.delete("storage/files/abc") is None


def test_a_picture_comes_back_as_its_bytes(client):
    """M1008: the marketplace preview's pictures are JPEGs we stream. Decoding
    one as JSON raised, so every generated operation for an image route was a
    method that could only fail."""
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 32
    queue(200, jpeg, Content_Type="image/jpeg")
    assert client.get("market/files/abc/preview/image") == jpeg


def test_json_comes_back_decoded_whatever_the_charset(client):
    queue(200, {"ok": True}, Content_Type="application/json; charset=utf-8")
    assert client.get("storage/files") == {"ok": True}


def test_a_structured_json_type_is_decoded(client):
    """`application/vnd.*+json` and friends carry JSON, whatever the subtype."""
    queue(200, {"ok": True}, Content_Type="application/vnd.flowpydisk.thing+json")
    assert client.get("storage/files") == {"ok": True}


def test_a_body_with_no_content_type_is_still_decoded_as_json(client):
    """Today's behaviour for a reply that names no type, kept as it was."""
    queue(200, b'{"ok": true}')
    assert client.get("storage/files") == {"ok": True}


def test_json_lines_come_back_as_text_not_decoded(client):
    """M8031: `memory.list_export()` answers one JSON document per line. Decoding
    it as one document raised, so the generated method could not be used."""
    lines = b'{"id": "a"}\n{"id": "b"}\n'
    queue(200, lines, Content_Type="application/x-ndjson")
    assert client.get("memory/export") == '{"id": "a"}\n{"id": "b"}\n'


def test_jsonl_as_a_media_type_comes_back_as_text(client):
    queue(200, b'{"id": "a"}\n', Content_Type="application/jsonl")
    assert client.get("memory/export") == '{"id": "a"}\n'


def test_csv_comes_back_as_text(client):
    """The tables export and its CSV download (M8031)."""
    queue(200, "name,qty\ncafé,2\n".encode(), Content_Type="text/csv; charset=utf-8")
    assert client.get("tables/export") == "name,qty\ncafé,2\n"


def test_markdown_comes_back_as_text(client):
    queue(200, b"# Title\n\nBody\n", Content_Type="text/markdown")
    assert client.get("drafts/download") == "# Title\n\nBody\n"


def test_any_other_type_comes_back_as_its_bytes(client):
    """Not JSON and not text: a zip, a PDF, a stream nobody named. Bytes, so the
    caller gets the file exactly as it was sent."""
    blob = b"PK\x03\x04\x00\x01binary"
    queue(200, blob, Content_Type="application/octet-stream")
    assert client.get("storage/files/abc/raw") == blob


def test_a_zip_comes_back_as_its_bytes(client):
    blob = b"PK\x03\x04zip-body"
    queue(200, blob, Content_Type="application/zip")
    assert client.get("storage/folders/abc/zip") == blob


def test_an_empty_text_body_is_none_as_an_empty_body_always_is(client):
    queue(200, None, Content_Type="text/csv")
    assert client.get("tables/export") is None


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_hands_back_its_location_as_download_url(client, status):
    """M8299: seven operations answer 302 to a presigned link. The client never
    read the Location, so every one of them returned None. The shape is MCP's
    `get_project_attachment_download_url`: `{"download_url": <Location>}`."""
    queue(status, None, Location="https://r2.example/obj?sig=1")
    assert client.get("projects/attachments/abc/content") == {"download_url": "https://r2.example/obj?sig=1"}


def test_a_redirect_is_not_followed(client):
    """The link is handed back, not fetched: following it would download the
    file's bytes, and a presigned link must not carry our Bearer header."""
    queue(302, None, Location="/elsewhere")
    assert client.get("storage/files/abc/raw") == {"download_url": "/elsewhere"}
    assert [s["path"] for s in SEEN] == ["/api/v1/storage/files/abc/raw"]


def test_a_generated_redirect_operation_returns_the_link(client):
    """The generated method, end to end: it returned None before M8299."""
    queue(302, None, Location="https://r2.example/att")
    assert client.projects.get_content_attachments("abc") == {"download_url": "https://r2.example/att"}


def test_a_redirect_without_a_location_is_raised_not_returned_as_none(client):
    """A redirect with nowhere to go is a broken reply. None would read as
    "nothing there", which is the silent failure M8299 was about."""
    queue(302, None)
    with pytest.raises(FlowpyDiskError, match="Location") as exc:
        client.get("projects/attachments/abc/content")
    assert exc.value.status == 302


def test_not_modified_is_still_none(client):
    """304 is the reply to `If-None-Match` (`banners.list_banners`), not a
    redirect, and keeps the empty-body answer it always had."""
    queue(304, None)
    assert client.get("banners") is None


def test_an_api_key_is_required():
    with pytest.raises(ValueError, match="api_key"):
        FlowpyDisk(api_key="")


def test_a_missing_key_names_where_the_app_keeps_keys():
    # The web app mints keys in Settings > API keys & webhooks; its address is
    # still /settings/developer (M9212).
    with pytest.raises(ValueError) as caught:
        FlowpyDisk(api_key="")
    assert "Settings > API keys & webhooks" in str(caught.value)
    assert "API Keys" not in str(caught.value)


# -- the errors ------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "cls"),
    [
        (400, InvalidRequest),
        (401, AuthError),
        (402, LimitExceeded),
        (403, AuthError),
        (404, NotFound),
        (413, LimitExceeded),
        (422, InvalidRequest),
        (429, Throttled),
    ],
)
def test_each_status_raises_the_class_a_caller_can_act_on(client, status, cls):
    queue(status, {"code": "whatever", "detail": "no"})
    with pytest.raises(cls):
        client.get("storage/files")


def test_an_unmapped_status_stays_the_base_class(client):
    """A 418 is not an InvalidRequest, and saying so wrongly is worse than
    saying nothing. The base class carries the status either way."""
    queue(418, {"detail": "teapot"})
    with pytest.raises(FlowpyDiskError) as caught:
        client.get("storage/files")
    assert type(caught.value) is FlowpyDiskError
    assert caught.value.status == 418


def test_the_backend_code_survives_onto_the_exception(client):
    """The whole point of five classes over sixty-seven: the class says what
    you can do, `.code` says exactly what happened."""
    queue(413, {"code": "file_too_large", "detail": "File exceeds the 20 GB per-file limit."})
    with pytest.raises(LimitExceeded) as caught:
        client.post("storage/files")
    assert caught.value.code == "file_too_large"
    assert caught.value.status == 413
    assert "20 GB" in str(caught.value)
    # And the code is IN the repr, so a traceback in somebody's log is
    # actionable without the debugger they no longer have attached.
    assert "file_too_large" in str(caught.value)


def test_a_body_with_no_envelope_does_not_invent_a_code(client):
    """A proxy's HTML 502. `.code` must stay None rather than becoming a string
    the backend never sent."""
    RESPONSES.append((502, None, {}))
    with pytest.raises(FlowpyDiskError) as caught:
        client.post("storage/files")
    assert caught.value.code is None
    assert caught.value.status == 502


def test_a_not_found_is_raised_as_it_came_without_a_second_request(client):
    """M2893: folder keys are retired, so a 404 no longer sends a follow-up
    `GET /auth/api-keys` to ask whether the key is confined to a folder."""
    queue(404, {"code": "folder_not_found", "detail": "Not found."})
    with pytest.raises(NotFound) as caught:
        client.get("storage/folders/abc")
    assert caught.value.code == "folder_not_found"
    assert "confined" not in str(caught.value)
    assert [s["path"] for s in SEEN] == ["/api/v1/storage/folders/abc"]


def test_throttled_carries_the_servers_own_number(client):
    queue(429, {"code": "throttled"}, **{"Retry-After": "7"})
    queue(429, {"code": "throttled"}, **{"Retry-After": "7"})
    with pytest.raises(Throttled) as caught:
        client.post("storage/files")  # POST: not retried, so this raises at once
    assert caught.value.retry_after == 7.0


def test_a_retry_after_that_is_a_date_is_not_guessed_at(client):
    """The header also permits an HTTP-date. A misparsed one makes a caller
    sleep for the wrong length and blame the SDK, so None is the honest
    answer."""
    queue(429, {"code": "throttled"}, **{"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})
    with pytest.raises(Throttled) as caught:
        client.post("storage/files")
    assert caught.value.retry_after is None


# -- retries ---------------------------------------------------------------


def test_a_get_retries_a_500_and_then_succeeds(client):
    queue(500, {"detail": "boom"})
    queue(200, {"results": [{"id": "1"}]})
    assert client.get("storage/files") == {"results": [{"id": "1"}]}
    assert len(SEEN) == 2


def test_a_post_is_never_retried(client):
    """A retried create is a duplicate row. Without an idempotency key, "the
    connection dropped" and "it was created and the response was lost" are
    indistinguishable from the client - and one of those two answers charges
    somebody twice."""
    queue(500, {"detail": "boom"})
    queue(200, {"id": "1"})
    with pytest.raises(FlowpyDiskError):
        client.post("storage/files")
    assert len(SEEN) == 1


def test_a_post_with_an_idempotency_key_sends_it_and_is_retried(client):
    """4z217 G4: with a key the server makes the change once and replays its
    reply, so the retry is safe, and every attempt carries the same key."""
    queue(503, {"detail": "busy"})
    queue(201, {"id": "1"})
    assert client.storage.create_folders(json={"name": "a"}, idempotency_key="k-1") == {"id": "1"}
    assert len(SEEN) == 2
    assert [s["headers"].get("Idempotency-Key") for s in SEEN] == ["k-1", "k-1"]


def test_a_generated_write_takes_idempotency_key(client):
    queue(201, {"id": "1"})
    client.storage.create_folders(json={"name": "a"}, idempotency_key="k-2")
    assert SEEN[0]["headers"].get("Idempotency-Key") == "k-2"
    assert SEEN[0]["path"] == "/api/v1/storage/folders"


def test_a_generated_write_takes_if_match(client):
    """M6943: no SDK call could send If-Match, so a careful write could not
    refuse to overwrite a newer version. Every header in the spec is an
    argument now, read from the spec."""
    queue(200, {"id": "f-1"})
    client.storage.update_content_files("f-1", json={}, if_match='"abc"')
    assert SEEN[0]["headers"].get("If-Match") == '"abc"'
    assert SEEN[0]["method"] == "PUT"


def test_an_unset_header_argument_sends_no_header(client):
    queue(200, {"id": "f-1"})
    client.storage.update_content_files("f-1", json={})
    assert "If-Match" not in SEEN[0]["headers"]
    assert "Idempotency-Key" not in SEEN[0]["headers"]


def test_no_method_sends_a_workspace_header():
    """M3762 stands: the server ignores Workspace-Id for an API key, so no
    generated method takes it (`generate.SKIPPED_HEADERS`)."""
    import flowpydisk._generated.operations as operations

    assert '"Workspace-Id"' not in Path(operations.__file__).read_text()


def test_no_key_sends_no_header(client):
    queue(201, {"id": "1"})
    client.post("storage/folders", json={"name": "a"})
    assert "Idempotency-Key" not in SEEN[0]["headers"]


def test_a_400_is_not_retried(client):
    """It will be refused identically however many times it is sent. Retrying
    just makes the caller wait to see their own mistake."""
    queue(400, {"code": "bad_filter"})
    with pytest.raises(InvalidRequest):
        client.get("storage/files")
    assert len(SEEN) == 1


# -- pagination ------------------------------------------------------------


def test_paginate_walks_every_page_and_stops_on_a_short_one(client):
    queue(200, {"results": [{"id": str(i)} for i in range(3)]})
    queue(200, {"results": [{"id": "3"}]})
    rows = list(client.paginate("storage/files", limit=3))

    assert [r["id"] for r in rows] == ["0", "1", "2", "3"]
    assert len(SEEN) == 2
    assert "offset=0" in SEEN[0]["path"]
    assert "offset=3" in SEEN[1]["path"]


def test_paginate_handles_a_bare_list(client):
    """Not every listing in this API is enveloped, and a generator that only
    understood one shape would silently yield nothing for the other."""
    queue(200, [{"id": "a"}])
    assert [r["id"] for r in client.paginate("storage/folders", limit=50)] == ["a"]


def test_paginate_keeps_the_callers_own_params(client):
    queue(200, {"results": []})
    list(client.paginate("storage/files", params={"ordering": "-created_at"}))
    assert "ordering=-created_at" in SEEN[0]["path"]


# -- error messages a person can read --------------------------------------


def test_a_field_error_reads_as_a_sentence_not_a_dict_repr(client):
    """DRF's serializer refusals are `{field: [messages]}`, and the quickstart
    hit one on its first run against a live server: a 300-character file name.

    Left alone it reaches the caller as `{'name': ['Ensure this field has…']}`
    - a dict repr inside an exception message, which is what makes an SDK feel
    like a thin wrapper over `requests`."""
    queue(400, {"name": ["Ensure this field has no more than 255 characters."]})
    with pytest.raises(InvalidRequest) as caught:
        client.post("storage/uploads")
    assert "name: Ensure this field has no more than 255 characters." in str(caught.value)


def test_several_field_errors_all_survive(client):
    queue(400, {"name": ["Too long."], "size_bytes": ["Must be positive."]})
    with pytest.raises(InvalidRequest) as caught:
        client.post("storage/uploads")
    message = str(caught.value)
    assert "name: Too long." in message
    assert "size_bytes: Must be positive." in message


def test_an_empty_body_falls_back_to_the_status(client):
    """A bare 404 with Content-Length: 0 is what `GET /storage/files/{id}`
    actually returns for a missing file - confirmed against a running server,
    not assumed. There is no code and no detail to report, and inventing
    either would be worse than the reason phrase."""
    RESPONSES.append((404, None, {}))
    with pytest.raises(NotFound) as caught:
        client.get("storage/files/does-not-exist")
    assert caught.value.code is None
    assert "Not Found" in str(caught.value)


# --- one version, everywhere (M8364) -----------------------------------------


def test_the_user_agent_carries_the_package_version():
    import flowpydisk
    import httpx

    seen = {}

    def handler(request):
        seen["ua"] = request.headers["User-Agent"]
        return httpx.Response(200, json={})

    with flowpydisk.FlowpyDisk(api_key="fd_x", transport=httpx.MockTransport(handler)) as client:
        client.request("GET", "whoami")
    assert seen["ua"] == f"flowpydisk-python/{flowpydisk.__version__}"


def test_the_package_version_is_the_pyproject_version():
    import tomllib
    from pathlib import Path

    import flowpydisk

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert flowpydisk.__version__ == tomllib.loads(pyproject.read_text())["project"]["version"]
