"""M8226: both searches take a folder filter, `folder_id`, through the
generated methods: `rag.list_search(q=..., folder_id=...)` as a query
parameter and `memory.create_search(json={..., "folder_id": ...})` in the body.
The spec check is in test_generated.py, which reads this repo's spec (M8361).
"""

from __future__ import annotations

import pytest
from flowpydisk import FlowpyDisk

FOLDER = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def sent(monkeypatch):
    calls = []
    client = FlowpyDisk(api_key="fd_test", base_url="http://127.0.0.1:9")

    def request(method, path, **kw):
        calls.append((method, path, kw.get("params"), kw.get("json")))
        return {"results": []}

    monkeypatch.setattr(client, "request", request)
    yield client, calls
    client.close()


def test_meaning_search_sends_the_folder(sent):
    client, calls = sent
    client.rag.list_search(q="refunds", folder_id=FOLDER)
    assert calls == [("GET", "rag/search", {"q": "refunds", "folder_id": FOLDER}, None)]


def test_fact_search_sends_the_folder_in_its_body(sent):
    client, calls = sent
    client.memory.create_search(json={"query": "renewal", "folder_id": FOLDER})
    ((method, path, _params, body),) = calls
    assert (method, path, body) == ("POST", "memories/search", {"query": "renewal", "folder_id": FOLDER})
