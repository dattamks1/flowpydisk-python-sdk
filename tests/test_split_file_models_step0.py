"""Data-layer split, step 0: what the SDK hands back for a file.

The split moves app-only columns of the server's file row (folder, drive,
checklist, preview, Discover flags, renditions, source file and more) into a
table of their own. The JSON a client reads must not change, and the SDK is a
client: whatever it hands a caller for a file is pinned here, from a full row
as the server sends it today (`FileSerializer`, 39 keys) and from a row that
is missing its optional keys.

The SDK has no file model class. A file is the decoded JSON object, and that
is the contract pinned: every key, in the server's order, every value as
sent. Timestamps stay strings, nulls stay null, nothing is added, renamed,
defaulted or coerced.

Hermetic like `test_transport.py`: a real HTTP server in a thread, no Django
and no network beyond loopback, so it runs in the public SDK repository too.
"""

from __future__ import annotations

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

import pytest
from flowpydisk import FlowpyDisk

NOTE_ID = "0f000000-0000-4000-8000-000000000001"
BARE_ID = "0f000000-0000-4000-8000-000000000003"
PHOTO_ID = "0f000000-0000-4000-8000-000000000004"
FOLDER_ID = "f0000000-0000-4000-8000-000000000001"
DOCX_ID = "0d000000-0000-4000-8000-000000000001"
OWNER = {"id": "11111111-1111-4111-8111-111111111111", "name": "Asha"}

#: The server's file row keys, in its order (`FileSerializer.Meta.fields`).
FILE_ROW_KEYS = [
    "id",
    "index_progress",
    "name",
    "folder",
    "drive",
    "kind",
    "size_bytes",
    "content_hash",
    "content_etag",
    "status",
    "created_at",
    "updated_at",
    "poster_url",
    "tile_url",
    "tile_status",
    "duration_seconds",
    "width",
    "height",
    "starred",
    "title",
    "description",
    "tags",
    "metadata_etag",
    "deleted_at",
    "is_discoverable",
    "is_mature_content",
    "public_image_url",
    "my_access",
    "shared_with_me",
    "shared",
    "preview",
    "owner_name",
    "owner",
    "updated_by",
    "is_mine",
    "folder_name",
    "collaborators",
    "checklist",
    "source_file",
]

#: A note carrying every app field a row can show.
NOTE = {
    "id": NOTE_ID,
    "index_progress": {"stage": "reading", "pages_searchable": 3, "pages_total": 10},
    "name": "Launch plan.md",
    "folder": FOLDER_ID,
    "drive": "my",
    "kind": "doc",
    "size_bytes": 412,
    "content_hash": "sha256:9e107d9d372bb6826bd81d3542a419d6",
    "content_etag": "9e107d9d372bb6826bd81d3542a419d6",
    "status": "ready",
    "created_at": "2026-12-01T09:00:00.123456Z",
    "updated_at": "2026-12-02T10:30:00.654321Z",
    "poster_url": "https://r2.test/poster.webp?X-Amz-Signature=abc",
    "tile_url": f"/api/v1/storage/files/{NOTE_ID}/tile?v=9e107d9d",
    "tile_status": "ready",
    "duration_seconds": 12.5,
    "width": 1240,
    "height": 1754,
    "starred": True,
    "title": "Launch plan",
    "description": "Q1 launch",
    "tags": ["launch", "q1"],
    "metadata_etag": "m-3f2a",
    "deleted_at": None,
    "is_discoverable": True,
    "is_mature_content": False,
    "public_image_url": "https://app.test/i/tok_123",
    "my_access": "owner",
    "shared_with_me": False,
    "shared": True,
    "preview": "Launch plan\n- [x] Book venue\n- [ ] Send invites",
    "owner_name": "Asha",
    "owner": OWNER,
    "updated_by": OWNER,
    "is_mine": True,
    "folder_name": "Plans",
    "collaborators": [{"id": "22222222-2222-4222-8222-222222222222", "name": "Ravi", "avatar_url": None}],
    "checklist": {"done": 1, "total": 2},
    "source_file": DOCX_ID,
}

#: A row with no app field set: top level, no drive, nothing read, no bytes.
BARE = {
    **NOTE,
    "id": BARE_ID,
    "index_progress": None,
    "name": "upload.bin",
    "folder": None,
    "drive": None,
    "kind": "file",
    "size_bytes": 0,
    "content_hash": None,
    "content_etag": None,
    "status": "pending",
    "poster_url": None,
    "tile_url": None,
    "tile_status": "none",
    "duration_seconds": None,
    "width": None,
    "height": None,
    "starred": False,
    "title": "",
    "description": "",
    "tags": [],
    "is_discoverable": False,
    "public_image_url": None,
    "shared": False,
    "preview": "",
    "updated_by": None,
    "folder_name": None,
    "collaborators": None,
    "checklist": None,
    "source_file": None,
}

#: A row missing every optional key: what an older or trimmed reply may send.
SPARSE = {"id": BARE_ID, "name": "upload.bin", "kind": "file", "size_bytes": 0, "status": "pending"}

PHOTO = {**BARE, "id": PHOTO_ID, "name": "Venue.jpg", "kind": "image", "large_url": None}
RECENT = {
    "results": [{**NOTE, "opened_at": "2026-12-03T08:00:00+00:00", "position_seconds": None, "watched_at": None}],
    "limit": 20,
}
DOWNLOAD = {
    "download_url": "https://r2.test/obj?X-Amz-Signature=abc&X-Amz-Expires=3600",
    "name": "Launch plan.md",
    "size_bytes": 412,
    "content_etag": "9e107d9d372bb6826bd81d3542a419d6",
}
SEARCH_HIT = {
    "id": NOTE_ID,
    "name": "Launch plan.md",
    "title": "Launch plan",
    "snippet": "Book **venue**",
    "matched_in": "text",
    "kind": "doc",
    "is_discoverable": False,
    "tile_status": "none",
    "source_file": DOCX_ID,
    "updated_at": "2026-12-02T10:30:00.654321Z",
    "folder": {"id": FOLDER_ID, "name": "Plans"},
    "path": "Plans",
}

#: (method, path) -> body. Set per test; every request is recorded in SEEN.
ROUTES: dict[tuple[str, str], object] = {}
SEEN: list[tuple[str, str]] = []


class Handler(BaseHTTPRequestHandler):
    def _respond(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        path = urlsplit(self.path).path
        SEEN.append((self.command, path))
        key = (self.command, path)
        if key not in ROUTES:
            body, status = {"detail": f"no route {key}"}, 404
        else:
            body, status = ROUTES[key], 200
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        if self.command == "PUT":
            self.send_header("ETag", '"etag-1"')
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _respond

    def log_message(self, *a: object) -> None:
        """Silence, as in `test_transport.py`."""


@pytest.fixture
def client():
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    ROUTES.clear()
    SEEN.clear()
    with FlowpyDisk(api_key="fd_test", base_url=f"http://127.0.0.1:{httpd.server_address[1]}", retries=0) as c:
        yield c
    httpd.shutdown()
    httpd.server_close()


def _route(method: str, path: str, body: object) -> None:
    ROUTES[(method, f"/api/v1/{path}")] = body


def _same(got: object, sent: object) -> None:
    """Equal, in the same key order at every level, with the same types."""
    assert got == sent
    assert json.dumps(got) == json.dumps(sent)


# --- the rows themselves -----------------------------------------------------


def test_the_fixture_rows_are_the_servers_full_shape():
    assert list(NOTE) == FILE_ROW_KEYS
    assert list(BARE) == FILE_ROW_KEYS
    assert len(FILE_ROW_KEYS) == 39


@pytest.mark.parametrize("row", [NOTE, BARE], ids=["note", "bare"])
def test_get_one_file_hands_back_the_row_as_sent(client, row):
    _route("GET", f"storage/files/{row['id']}", row)
    got = client.storage.get_files(row["id"])
    _same(got, row)
    assert list(got) == FILE_ROW_KEYS


def test_the_app_fields_come_back_by_value_and_type(client):
    """The moving columns one by one, so a failure says which."""
    _route("GET", f"storage/files/{NOTE_ID}", NOTE)
    got = client.storage.get_files(NOTE_ID)
    assert (got["folder"], got["folder_name"], got["drive"]) == (FOLDER_ID, "Plans", "my")
    assert got["checklist"] == {"done": 1, "total": 2}
    assert got["preview"] == "Launch plan\n- [x] Book venue\n- [ ] Send invites"
    assert got["source_file"] == DOCX_ID
    assert (got["is_discoverable"], got["is_mature_content"]) == (True, False)
    assert (got["tile_status"], got["tile_url"]) == ("ready", f"/api/v1/storage/files/{NOTE_ID}/tile?v=9e107d9d")
    assert got["public_image_url"] == "https://app.test/i/tok_123"
    assert got["index_progress"] == {"stage": "reading", "pages_searchable": 3, "pages_total": 10}
    # Not parsed: a timestamp is the server's string, a duration its float.
    assert isinstance(got["created_at"], str)
    assert got["created_at"] == "2026-12-01T09:00:00.123456Z"
    assert isinstance(got["duration_seconds"], float)


def test_a_row_without_its_app_fields_keeps_every_null(client):
    _route("GET", f"storage/files/{BARE_ID}", BARE)
    got = client.storage.get_files(BARE_ID)
    for key in ("folder", "folder_name", "drive", "checklist", "source_file", "collaborators", "index_progress"):
        assert key in got
        assert got[key] is None
    assert (got["preview"], got["tags"], got["tile_status"]) == ("", [], "none")


def test_a_row_missing_optional_keys_gains_nothing(client):
    """Nothing is defaulted in: a key the server did not send is absent."""
    _route("GET", f"storage/files/{BARE_ID}", SPARSE)
    got = client.storage.get_files(BARE_ID)
    _same(got, SPARSE)
    assert "folder" not in got
    assert "checklist" not in got


# --- listings ----------------------------------------------------------------


def test_the_file_listing_hands_back_every_row_as_sent(client):
    _route("GET", "storage/files", [NOTE, BARE, SPARSE])
    _same(client.storage.list_files(folder=FOLDER_ID), [NOTE, BARE, SPARSE])


def test_a_paged_listing_keeps_its_envelope(client):
    page = {"count": 2, "limit": 2, "offset": 0, "results": [NOTE, BARE]}
    _route("GET", "storage/files", page)
    _same(client.storage.list_files(limit=2), page)


def test_paginate_yields_each_row_as_sent(client):
    _route("GET", "storage/files", {"count": 2, "limit": 200, "offset": 0, "results": [NOTE, BARE]})
    rows = list(client.paginate("storage/files"))
    _same(rows, [NOTE, BARE])


def test_media_recent_and_trash_hand_back_their_rows_as_sent(client):
    trash = {"folders": [], "files": [{**BARE, "deleted_at": "2026-12-04T12:00:00Z"}], "tables": []}
    _route("GET", "storage/media", [PHOTO])
    _route("GET", "storage/recent", RECENT)
    _route("GET", "storage/trash", trash)
    _same(client.storage.list_media(), [PHOTO])
    _same(client.storage.list_recent(), RECENT)
    _same(client.storage.list_trash(), trash)
    assert list(RECENT["results"][0])[-3:] == ["opened_at", "position_seconds", "watched_at"]


def test_search_file_hits_come_back_as_sent(client):
    files = {"results": [SEARCH_HIT], "fallback": False, "date_filter": None}
    agent = {"query": "venue", "count": 1, "results": [{**SEARCH_HIT, "entity_type": "file"}], "next_cursor": None}
    _route("GET", "storage/search", files)
    _route("GET", "search/agent", agent)
    _same(client.storage.list_search(q="venue"), files)
    _same(client.knowledge.list_agent(q="venue"), agent)


# --- writes that return the file, the download envelope, the upload ----------


def test_update_and_restore_hand_back_the_file_as_sent(client):
    _route("PATCH", f"storage/files/{NOTE_ID}", NOTE)
    _route("POST", f"storage/files/{NOTE_ID}/restore", NOTE)
    _same(client.storage.update_files(NOTE_ID, json={"name": "Launch plan.md"}), NOTE)
    _same(client.storage.restore_files(NOTE_ID), NOTE)


def test_the_download_envelope_comes_back_as_sent(client):
    _route("GET", f"storage/files/{NOTE_ID}/download", DOWNLOAD)
    got = client.storage.get_download_files(NOTE_ID)
    _same(got, DOWNLOAD)
    assert list(got) == ["download_url", "name", "size_bytes", "content_etag"]


def test_files_upload_returns_the_completed_row_as_sent(client, tmp_path):
    src = tmp_path / "Launch plan.md"
    src.write_bytes(b"# Launch plan\n")
    _route(
        "GET",
        "storage/upload-limits",
        {"max_file_bytes": 1000, "multipart_threshold_bytes": 100, "part_size_bytes": 20},
    )
    _route(
        "POST",
        "storage/uploads",
        {"file": {**BARE, "id": NOTE_ID}, "upload": {"url": "/api/v1/storage/_dev/blob/k1", "object_key": "k1"}},
    )
    _route("PUT", "storage/_dev/blob/k1", {})
    _route("POST", f"storage/uploads/{NOTE_ID}/complete", NOTE)
    got = client.files.upload(src)
    _same(got, NOTE)
    assert SEEN[-1] == ("POST", f"/api/v1/storage/uploads/{NOTE_ID}/complete")


def test_the_returned_row_is_the_callers_own_copy(client):
    """Two reads give two objects: editing one result changes no later one."""
    _route("GET", f"storage/files/{NOTE_ID}", NOTE)
    first = client.storage.get_files(NOTE_ID)
    first["checklist"]["done"] = 2
    second = client.storage.get_files(NOTE_ID)
    _same(second, copy.deepcopy(NOTE))
