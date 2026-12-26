"""M9224: `rag.list_search(q=..., include="rows")` asks for a table's rows by name, through the generated method."""

from __future__ import annotations

from flowpydisk import FlowpyDisk


def test_meaning_search_asks_for_rows_only_when_told(monkeypatch):
    calls = []
    client = FlowpyDisk(api_key="fd_test", base_url="http://127.0.0.1:9")
    monkeypatch.setattr(client, "request", lambda method, path, **kw: calls.append((method, path, kw["params"])))
    client.rag.list_search(q="refunds", include="rows")
    client.rag.list_search(q="refunds")
    client.close()
    assert calls == [
        ("GET", "rag/search", {"q": "refunds", "include": "rows"}),
        ("GET", "rag/search", {"q": "refunds"}),
    ]
