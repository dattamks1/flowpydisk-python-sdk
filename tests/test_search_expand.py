"""`expand=breadth` on both searches (batch dec11, owner 2026-12-11), through
the generated methods: `rag.list_search(q=..., expand="breadth")` as a query
parameter and `memory.create_search(json={..., "with_passages": True,
"expand": "breadth"})` in the body. The spec check is in test_generated.py,
which reads this repo's spec (M8365).
"""

from __future__ import annotations

import pytest
from flowpydisk import FlowpyDisk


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


def test_meaning_search_sends_expand(sent):
    client, calls = sent
    client.rag.list_search(q="everything Ana did", expand="breadth")
    assert calls == [("GET", "rag/search", {"q": "everything Ana did", "expand": "breadth"}, None)]


def test_fact_context_sends_expand_in_its_body(sent):
    client, calls = sent
    body = {"query": "everything Ana did", "with_passages": True, "expand": "breadth"}
    client.memory.create_search(json=body)
    assert calls[0][3] == body
