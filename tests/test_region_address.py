"""The client starts at the address of its key's region."""

from __future__ import annotations

import httpx
import pytest
from flowpydisk import DEFAULT_BASE_URL, DEFAULT_DATA_BASE_URL, Data, FlowpyDisk

APP = "https://app.flowpydisk.com"


def _asked(client_class, key, **kw):
    seen = []

    def answer(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={})

    with client_class(key, transport=httpx.MockTransport(answer), **kw) as client:
        client.get("me")
    return seen[0]


@pytest.mark.parametrize(
    ("client_class", "key", "url"),
    [
        (FlowpyDisk, "fd_secret", f"{APP}/api/v1/me"),
        (FlowpyDisk, "fd_us_secret", f"{APP}/us/api/v1/me"),
        (FlowpyDisk, "fd_eu_secret", f"{APP}/eu/api/v1/me"),
        (Data, "fdd_secret", f"{APP}/data/v1/me"),
        (Data, "fdd_test_secret", f"{APP}/data/v1/me"),
        (Data, "fdd_us_secret", f"{APP}/us/data/v1/me"),
        (Data, "fdd_test_eu_secret", f"{APP}/eu/data/v1/me"),
        (Data, "fdd_browser_us_secret", f"{APP}/us/data/v1/me"),
        # Only right after the kind of key, and only with its underscore.
        (FlowpyDisk, "fd_used", f"{APP}/api/v1/me"),
        (FlowpyDisk, "fd_x_us_secret", f"{APP}/api/v1/me"),
    ],
)
def test_a_key_starts_at_the_address_of_its_region(client_class, key, url):
    assert _asked(client_class, key) == url
    assert _asked(client_class, key, base_url=None) == url


def test_an_address_that_was_given_is_used_as_it_is():
    assert _asked(FlowpyDisk, "fd_us_s", base_url="http://localhost:8000") == "http://localhost:8000/api/v1/me"
    assert _asked(FlowpyDisk, "fd_us_s", base_url=DEFAULT_BASE_URL) == f"{APP}/api/v1/me"
    assert _asked(Data, "fdd_us_s", base_url=DEFAULT_DATA_BASE_URL) == f"{APP}/data/v1/me"
