"""M8515 and M8384: facts and passages within one token budget, and a score on
every fact found, through the generated `memory.create_search`.

The generated method passes the body on, so what pins the SDK leg is the call
it makes. The spec check is in test_generated.py, which reads this repo's
spec (M8365).
"""

from __future__ import annotations

import pytest
from flowpydisk import FlowpyDisk


@pytest.fixture
def sent(monkeypatch):
    calls = []
    client = FlowpyDisk(api_key="fd_test", base_url="http://127.0.0.1:9")

    def request(method, path, **kw):
        calls.append((method, path, kw.get("json")))
        return {"results": []}

    monkeypatch.setattr(client, "request", request)
    yield client, calls
    client.close()


def test_a_budgeted_context_is_a_fact_search_with_passages(sent):
    client, calls = sent
    client.memory.create_search(json={"query": "when does Acme renew", "with_passages": True, "budget_tokens": 4000})
    assert calls == [
        ("POST", "memories/search", {"query": "when does Acme renew", "with_passages": True, "budget_tokens": 4000})
    ]
