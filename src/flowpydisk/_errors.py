"""Five classes, and every error code the backend has.

SDK design plan, section 5. The worklist's C5 row asks for
"quota, size cap, scoped-key not-found, throttles, each with its own exception
and message". Measured against the tree on 2026-09-15, the backend returns
**67 distinct ``code`` values**, and sixty-seven exception classes is a
taxonomy nobody can hold in their head and an ``except`` clause nobody can
write.

So the split is by **what you can do about it**, and the exact code survives
on ``.code``:

    except Throttled as e:                  # back off, e.retry_after says how long
    except LimitExceeded as e:              # ask for more room, or send less
        if e.code == "file_too_large": …    # ...or handle exactly this one

Nothing is swallowed. ``.status``, ``.code``, ``.detail`` and the response
itself are all on the exception, so a caller who needs something this module
did not anticipate still has it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx


class FlowpyDiskError(Exception):
    """Anything the API refused, plus what it said about it.

    ``code`` is the backend's own string (``file_too_large``, ``no_workspace``,
    ``kind_not_publishable``, …) and is the value to branch on. It is ``None``
    only when a response carried no envelope at all - a proxy's 502, say - and
    that is worth distinguishing from an empty string, which would read as "the
    backend sent a code and it was blank".
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        detail: Any = None,
        response: Any = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail
        self.response = response

    def __str__(self) -> str:
        base = super().__str__()
        # The code in the repr, always. A traceback that says only "Not found"
        # sends somebody to the wrong problem; one that says
        # "Not found (code=folder_not_found, status=404)" does not.
        bits = [f"status={self.status}" if self.status else "", f"code={self.code}" if self.code else ""]
        suffix = ", ".join(b for b in bits if b)
        return f"{base} ({suffix})" if suffix else base


class ConnectionFailed(FlowpyDiskError):
    """No answer came: no connection, a dropped one or a timeout. ``status`` and ``code`` are None, and the
    ``httpx`` error is ``__cause__``. A write may or may not have been made, so check before sending it again,
    or send it with an ``idempotency_key``, which makes a repeat safe."""


@contextmanager
def connection_errors() -> Iterator[None]:
    """Raise ``httpx``'s own errors as `ConnectionFailed`. The URL is left out: a presigned one is a credential."""
    try:
        yield
    except httpx.RequestError as exc:
        raise ConnectionFailed(f"The server did not answer ({type(exc).__name__}).") from exc


@contextmanager
def upload_errors() -> Iterator[None]:
    """Raise what the HTTP library says when more or fewer bytes are sent than were announced: the file was written to
    while it was read. It comes from under ``httpx``, so it is known by its name."""
    try:
        yield
    except Exception as exc:
        found = exc.__cause__ if isinstance(exc, ConnectionFailed) else exc
        if type(found).__name__ != "LocalProtocolError":
            raise
        raise FlowpyDiskError(
            "The file changed while it was being uploaded, so its size is not the one announced. Upload it again.",
            code="file_changed",
        ) from exc


class AuthError(FlowpyDiskError):
    """401 and 403. The key is wrong, expired, or not allowed to do this."""


class NotFound(FlowpyDiskError):
    """404. The object does not exist, or is outside the space this key acts
    in: the server answers not-found rather than forbidden, on purpose,
    because forbidden would confirm the thing exists.

    The client once asked the server whether a folder-scoped key was behind
    a 404 and named the folder. Folder keys are retired, so it no longer asks
    (M2893).
    """


class WrongRegion(FlowpyDiskError):
    """421 `wrong_region`: the workspace or key belongs to a region other than the one that answered. It never says whether
    the thing exists. With no ``base_url`` a client calls its key's own region, so this means that another one was set, or
    that the key moved to another region with its account. The message names the address to use."""


class InvalidRequest(FlowpyDiskError):
    """400 and 422. The call itself was wrong - a bad filter, an unknown kind."""


class LimitExceeded(FlowpyDiskError):
    """402 and 413. Quota, the per-file cap, a plan limit.

    Distinct from InvalidRequest because the remedy is different in kind: the
    call was well formed and the account cannot currently accommodate it.
    """


class Throttled(FlowpyDiskError):
    """429. ``retry_after`` is seconds, when the response said so."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.retry_after = retry_after


#: Status -> class. Anything unmapped raises the base class rather than being
#: forced into the nearest one: a 418 or a 502 is not an InvalidRequest, and
#: saying so wrongly is worse than saying nothing.
BY_STATUS: dict[int, type[FlowpyDiskError]] = {
    400: InvalidRequest,
    401: AuthError,
    402: LimitExceeded,
    403: AuthError,
    404: NotFound,
    413: LimitExceeded,
    421: WrongRegion,
    422: InvalidRequest,
    429: Throttled,
}


# -- The data API's codes (docs/api/data-openapi.yaml) -----------------------
#
# Each subclasses the class its status already raised, so an `except AuthError`
# or `except LimitExceeded` written before these existed keeps catching them.
# Only `Data` maps by code; the app client's status mapping is unchanged.


class InvalidCredentials(AuthError):
    """401 `invalid_credentials`: no key, or one that is not valid."""


class Forbidden(AuthError):
    """403 `forbidden`: a read-only key on a write, or a key limited to some
    workspaces creating one."""


class CapabilityOff(AuthError):
    """403 `capability_off`: the plan does not include records."""


class OutOfCredits(LimitExceeded):
    """402 `out_of_credits`: the account's credits are at zero, so AI work is refused. Reads, writes and
    deletes keep working. Buy credits in the developer console."""


class KeyLimitReached(LimitExceeded):
    """402 `key_limit_reached`: this API key has spent its own credit limit, so AI work asked for with it is refused
    until ``resets_at``. The account may have credits, and everything else keeps working. ``limit`` and ``spent`` are
    decimal credits, ``period`` is ``day`` or ``month`` (UTC). Each is None when the reply carried none."""

    def __init__(
        self,
        message: str,
        *,
        limit: str | None = None,
        spent: str | None = None,
        period: str | None = None,
        resets_at: str | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(message, **kw)
        self.limit = limit
        self.spent = spent
        self.period = period
        self.resets_at = resets_at


class StorageNeedsCredits(LimitExceeded):
    """402 `storage_needs_credits`: the account has no credits and this upload goes past its free storage. Nothing was
    deleted. ``used_bytes``, ``free_bytes`` and ``requested_bytes`` are None when the reply carried none."""

    def __init__(
        self,
        message: str,
        *,
        used_bytes: int | None = None,
        free_bytes: int | None = None,
        requested_bytes: int | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(message, **kw)
        self.used_bytes = used_bytes
        self.free_bytes = free_bytes
        self.requested_bytes = requested_bytes


class EstimateOverBalance(LimitExceeded):
    """402 `estimate_over_balance`: the free credits are under 80 percent of the estimate. ``estimate`` is what the
    work would cost, or None when the reply carried none. ``accept_estimate=True`` goes ahead."""

    def __init__(self, message: str, *, estimate: dict | None = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.estimate = estimate


class WorkspaceLimit(LimitExceeded):
    """409 `workspace_limit`: the account's workspace limit is reached, or it has its one test workspace already."""


class TestWorkspaceFull(LimitExceeded):
    """409 `test_workspace_full`: the file does not fit in what a test workspace may store. ``used_bytes``,
    ``limit_bytes`` and ``requested_bytes`` are None when the reply carried none."""

    __test__ = False  # not a test class, for a pytest that imports it

    def __init__(
        self,
        message: str,
        *,
        used_bytes: int | None = None,
        limit_bytes: int | None = None,
        requested_bytes: int | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(message, **kw)
        self.used_bytes = used_bytes
        self.limit_bytes = limit_bytes
        self.requested_bytes = requested_bytes


class RecordTooLarge(LimitExceeded):
    """413 `record_too_large`."""


class RequestTooLarge(LimitExceeded):
    """413 `request_too_large`: the body of the request is over 8 MB. Send less in one call, such as fewer items in a
    batch. The bytes of a file go to its ``upload_url`` and do not count."""


class BatchRefused(FlowpyDiskError):
    """409 `batch_refused`: an item of an ``atomic`` batch was refused, so nothing was written. ``results`` has one entry
    per item, ``error`` for the refused ones and ``not_applied`` for the others, or is None when the reply carried none."""

    def __init__(self, message: str, *, results: list | None = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.results = results


class ReplacementClosed(FlowpyDiskError):
    """409 `replacement_closed`: a newer replacement of the file was begun, or this one was not completed within a day.
    The file was not changed by it."""


class CollectionModeConflict(FlowpyDiskError):
    """409 `collection_mode_conflict`: the collection is in the other mode."""


class ExternalRefTaken(FlowpyDiskError):
    """409 `external_ref_taken`."""


class VersionConflict(FlowpyDiskError):
    """409 `version_conflict`. ``current`` is the stored record, or None."""

    def __init__(self, message: str, *, current: Any = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.current = current


class FactNotCurrentError(FlowpyDiskError):
    """409 `fact_not_current`: the fact id names a version an edit replaced. ``current_id`` is the version to edit,
    or None when the reply carried none."""

    def __init__(self, message: str, *, current_id: str | None = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.current_id = current_id


#: Data API ``code`` -> class. Unknown codes fall back to the status mapping.
BY_DATA_CODE: dict[str, type[FlowpyDiskError]] = {
    "invalid_credentials": InvalidCredentials,
    "forbidden": Forbidden,
    "capability_off": CapabilityOff,
    "out_of_credits": OutOfCredits,
    "key_limit_reached": KeyLimitReached,
    "storage_needs_credits": StorageNeedsCredits,
    "estimate_over_balance": EstimateOverBalance,
    "workspace_limit": WorkspaceLimit,
    "test_workspace_full": TestWorkspaceFull,
    "record_too_large": RecordTooLarge,
    "request_too_large": RequestTooLarge,
    "batch_refused": BatchRefused,
    "replacement_closed": ReplacementClosed,
    "collection_mode_conflict": CollectionModeConflict,
    "external_ref_taken": ExternalRefTaken,
    "version_conflict": VersionConflict,
    "fact_not_current": FactNotCurrentError,
}

#: The fields of the reply that these errors carry as attributes of the same name.
REPLY_FIELDS: dict[type[FlowpyDiskError], tuple[str, ...]] = {
    KeyLimitReached: ("limit", "spent", "period", "resets_at"),
    StorageNeedsCredits: ("used_bytes", "free_bytes", "requested_bytes"),
    TestWorkspaceFull: ("used_bytes", "limit_bytes", "requested_bytes"),
    BatchRefused: ("results",),
}

__all__ = [
    "BY_DATA_CODE",
    "REPLY_FIELDS",
    "AuthError",
    "BatchRefused",
    "CapabilityOff",
    "CollectionModeConflict",
    "ConnectionFailed",
    "EstimateOverBalance",
    "ExternalRefTaken",
    "FactNotCurrentError",
    "FlowpyDiskError",
    "Forbidden",
    "InvalidCredentials",
    "InvalidRequest",
    "KeyLimitReached",
    "LimitExceeded",
    "NotFound",
    "OutOfCredits",
    "RecordTooLarge",
    "ReplacementClosed",
    "RequestTooLarge",
    "StorageNeedsCredits",
    "TestWorkspaceFull",
    "Throttled",
    "VersionConflict",
    "WorkspaceLimit",
    "WrongRegion",
]
