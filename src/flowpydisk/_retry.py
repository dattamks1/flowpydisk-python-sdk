"""When a call is sent again, and how long it waits first."""

from __future__ import annotations

import math
import uuid

import httpx

#: The longest a retry waits, whatever ``Retry-After`` says. The error keeps the server's own number.
MAX_WAIT = 60.0

#: 5xx and 429 only. A 4xx will be refused identically however many times it is
#: sent, and retrying it just makes the caller wait to see their own mistake.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def one_write() -> dict[str, str]:
    """A fresh ``Idempotency-Key`` for one call of a write that names the version it expects. Its retries carry the
    same key, so a write that was saved but answered by an error gets its own first reply, not a conflict with
    itself."""
    return {"Idempotency-Key": str(uuid.uuid4())}


def retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        told = float(raw)
        return told if math.isfinite(told) and told >= 0 else None
    except ValueError:
        # The header also allows an HTTP-date. Rare here, and a wrong number is
        # worse than none: a caller who sleeps on a misparsed date sleeps for
        # the wrong length and blames the SDK.
        return None


def backoff(response: httpx.Response | None, attempt: int) -> float:
    """The server's number if it gave one, otherwise 0.5s, 1s, 2s, and never more than `MAX_WAIT`.

    `Retry-After` wins over the schedule, always. The server knows when its
    window reopens and the client is guessing; ignoring it is how a client
    retries into the same 429 three times and calls the API flaky.
    """
    told = retry_after(response) if response is not None else None
    return min(told if told is not None else 0.5 * (2**attempt), MAX_WAIT)
