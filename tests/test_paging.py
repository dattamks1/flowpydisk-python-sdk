"""`paginate` against every shape of listing the API has. Each server here keeps its own rule about `limit` and `offset`,
so a walk that ends early, repeats a row or never ends shows as a wrong list."""

from __future__ import annotations

from itertools import islice

import httpx
import pytest
from flowpydisk import Data, FlowpyDisk

WS = "11111111-2222-3333-4444-555555555555"


class Listing:
    """`rows` behind a listing. `honours=False` ignores limit and offset, `cap` is the most one page may hold."""

    def __init__(self, rows, *, honours=True, cap=500, shape="results", more=None, count=False, echo=False):
        self.rows, self.honours, self.cap, self.shape = rows, honours, cap, shape
        self.more, self.count, self.echo, self.asked = more, count, echo, []

    def __call__(self, request):
        q = request.url.params
        offset, limit = int(q.get("offset", 0)), min(int(q["limit"]), self.cap)
        self.asked.append(offset)
        page = self.rows[offset : offset + limit] if self.honours else self.rows
        # A signed link is another one on each request.
        page = [{**row, "url": f"https://s.example/{len(self.asked)}"} for row in page]
        if self.shape == "list":
            return httpx.Response(200, json=page)
        body = {"results": page}
        if self.more:
            body["has_more"] = offset + len(page) < len(self.rows)
        if self.count:
            body["count"] = len(self.rows)
        if self.echo:
            body["offset"] = offset
        return httpx.Response(200, json=body)


def _rows(n):
    return [{"id": f"r{i}"} for i in range(n)]


def _walk(server, **kw):
    client = FlowpyDisk(api_key="fd_x", transport=httpx.MockTransport(server))
    # Never the whole of a walk that does not end.
    return [row["id"] for row in islice(client.paginate("x", **kw), 5000)]


SHAPES = {
    "bare list": {"shape": "list"},
    "results only": {},
    "count": {"count": True},
    "has_more": {"more": True},
    "has_more, count and offset": {"more": True, "count": True, "echo": True},
}


@pytest.mark.parametrize("n", [0, 1, 49, 50, 51, 100, 130, 199, 200, 201, 400, 450])
@pytest.mark.parametrize("cap", [50, 500])
@pytest.mark.parametrize("shape", SHAPES)
def test_a_paged_listing_gives_every_row_once(shape, cap, n):
    assert _walk(Listing(_rows(n), cap=cap, **SHAPES[shape])) == [f"r{i}" for i in range(n)]


@pytest.mark.parametrize("n", [0, 1, 30, 199, 200, 201, 250])
@pytest.mark.parametrize("shape", ["bare list", "results only", "count", "has_more"])
def test_a_listing_with_no_pages_is_given_once_and_ends(shape, n):
    server = Listing(_rows(n), honours=False, **SHAPES[shape])
    server.more = None  # it cannot say there is more
    assert _walk(server) == [f"r{i}" for i in range(n)]
    assert len(server.asked) <= 2


def test_a_listing_that_says_it_ended_is_not_asked_again():
    for shape in ("count", "has_more"):
        server = Listing(_rows(30), **SHAPES[shape])
        assert len(_walk(server)) == 30 and server.asked == [0]


def test_an_unpaged_listing_that_changed_between_the_two_requests_is_not_given_twice():
    rows = _rows(6)
    server = Listing(rows, honours=False)
    client = FlowpyDisk(api_key="fd_x", transport=httpx.MockTransport(server))
    seen = []
    for row in client.paginate("tasks"):
        seen.append(row["id"])
        if row["id"] == "r5":
            server.rows = [{"id": "new"}, *rows[3:]]
    assert seen == [f"r{i}" for i in range(6)]


def test_a_row_that_moved_onto_the_next_page_does_not_end_the_walk():
    rows = _rows(8)
    server = Listing(rows)
    client = FlowpyDisk(api_key="fd_x", transport=httpx.MockTransport(server))
    seen = []
    for row in client.paginate("x", limit=4):
        if not seen:
            server.rows = [{"id": "new"}, *rows]
        seen.append(row["id"])
    assert seen == ["r0", "r1", "r2", "r3", "r3", "r4", "r5", "r6", "r7"]


@pytest.mark.parametrize("name", ["cursor", "before", "after"])
def test_a_listing_with_a_marker_is_followed_by_it(name):
    pages = {None: (["a", "b"], "m1"), "m1": ([], "m2"), "m2": (["c"], None)}

    def server(request):
        ids, told = pages[request.url.params.get(name)]
        return httpx.Response(200, json={"results": [{"id": i} for i in ids], f"next_{name}": told})

    assert _walk(server) == ["a", "b", "c"]


def test_a_marker_that_does_not_move_ends_the_walk():
    def server(request):
        return httpx.Response(200, json={"results": [{"id": "a"}], "next_cursor": "same", "has_more": True})

    assert _walk(server) == ["a", "a"]


def _data(server):
    return Data(api_key="fdd_x", transport=httpx.MockTransport(server))


@pytest.mark.parametrize(
    "walk",
    [
        lambda d, **kw: d.memories.iter(WS, **kw),
        lambda d, **kw: d.jobs.iter(WS, **kw),
        lambda d, **kw: d.webhooks.iter_deliveries(WS, "w", **kw),
        lambda d, **kw: d.files.iter(WS, **kw),
        lambda d, **kw: d.records.iter(WS, "c", **kw),
        lambda d, **kw: d.links.iter(WS, **kw),
    ],
)
def test_every_data_iter_walks_the_pages_and_starts_where_it_is_told(walk):
    pages = {None: ("a", "m1"), "m1": ("b", "m2"), "m2": ("c", None)}

    def server(request):
        row, told = pages[request.url.params.get("cursor")]
        return httpx.Response(200, json={"results": [row], "next_cursor": told, "has_more": told is not None})

    assert list(walk(_data(server))) == ["a", "b", "c"]
    assert list(walk(_data(server), cursor="m1")) == ["b", "c"]


def test_the_deliveries_walk_keeps_its_filter():
    asked = []

    def server(request):
        asked.append(request.url.params.get("status"))
        return httpx.Response(200, json={"results": [1], "next_cursor": None if len(asked) == 2 else "m"})

    assert list(_data(server).webhooks.iter_deliveries(WS, "w", status="failed")) == [1, 1]
    assert asked == ["failed", "failed"]


def test_deleted_workspaces_can_be_walked():
    asked = []

    def server(request):
        asked.append((request.url.params["page"], request.url.params.get("deleted")))
        return httpx.Response(200, json={"results": ["w"], "next_page": 2 if len(asked) == 1 else None})

    assert list(_data(server).workspaces.iter(deleted=True)) == ["w", "w"]
    assert asked == [("1", "true"), ("2", "true")]
