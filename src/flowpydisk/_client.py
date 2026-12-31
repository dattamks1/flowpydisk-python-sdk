"""The transport: auth, errors, retries, pagination.

SDK design plan, sections 3 and 4. Everything a generated
operation needs and cannot have. The generated layer (C3) will call
``client.request(...)``; nothing below it knows about any particular endpoint,
which is why this file can be finished before the generator is chosen.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from typing import Any, Self
from urllib.parse import urljoin

import httpx

from ._errors import (
    BY_STATUS,
    REPLY_FIELDS,
    ConnectionFailed,
    EstimateOverBalance,
    FactNotCurrentError,
    FlowpyDiskError,
    Throttled,
    VersionConflict,
    connection_errors,
)
from ._generated.operations import ALIASES, NAMESPACES
from ._retry import RETRYABLE_STATUS, backoff, one_write, retry_after
from ._version import __version__
from .files import Files
from .index import Index

DEFAULT_BASE_URL = "https://app.flowpydisk.com"

#: A key of the US or the EU has its region right after its kind. One of India has none.
_KEY_REGION = re.compile(r"(?:fdd_browser_|fdd_test_|fdd_|fd_)(us|eu)_")

#: Verbs that may be retried without a key. A retried POST is a duplicate row,
#: because "the connection dropped" and "it was created and the response was
#: lost" are indistinguishable from here. DELETE is in because deleting twice
#: is the same state as deleting once. *Updated 2026-11-27 (4z217 G4):* a call
#: that sends an ``Idempotency-Key`` header (a generated write's
#: ``idempotency_key=``) is retried whatever its verb, because the server then
#: makes the change once and replays its first reply to the retry.
RETRYABLE_METHODS = frozenset({"GET", "HEAD", "PUT", "DELETE"})

#: Verbs sent again when no answer came at all, and any keyed write: a read changes nothing, and a keyed write is
#: made once. An unkeyed write may have been made, so its `ConnectionFailed` goes to the caller.
RESENT_METHODS = frozenset({"GET", "HEAD"})

#: Replies that point somewhere else, the set MCP's
#: `get_project_attachment_download_url` reads. 304 is not here: it answers
#: `If-None-Match` and keeps its empty-body None.
REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})

#: How a listing that does not page by ``offset`` names its next page: ``next_cursor`` is sent back as ``cursor``.
MARKERS = ("cursor", "before", "after")

DEFAULT_RETRIES = 2
DEFAULT_TIMEOUT = 30.0


def address_for(api_key: str, default: str) -> str:
    """``default``, one of our addresses, in the region ``api_key`` says it is from."""
    region = _KEY_REGION.match(api_key or "")
    return default.replace(DEFAULT_BASE_URL, f"{DEFAULT_BASE_URL}/{region[1]}", 1) if region else default


class _HttpClient:
    """Transport shared by `FlowpyDisk` (the app API) and `Data` (the data API):
    auth, retries, pagination, error raising. Knows no endpoint."""

    #: Joined onto ``base_url`` before every path.
    _PATH_PREFIX = ""
    _MISSING_KEY = "api_key is required."

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError(self._MISSING_KEY)
        self.base_url = base_url.rstrip("/") + "/"
        self.retries = retries
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": f"flowpydisk-python/{__version__}",
        }
        self._http = httpx.Client(headers=headers, timeout=timeout, transport=transport)

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- the one call everything else is built on --------------------------

    def request(self, method: str, path: str, *, repeatable: bool = False, **kw: Any) -> Any:
        """Send one request, raise on refusal, return the decoded body.

        ``path`` is relative to the API root (``storage/files``), so a
        generated operation never has to know the deployment's hostname.

        ``repeatable`` says the server makes this write once however often it is
        sent, with no key, so it is retried as a read is. Only for a call whose
        server side is known to work that way, also while the first is running.

        A DELETE answered by a 5xx and then, when it is sent again, by a 404 is
        done: the thing is gone. It returns None.
        """
        url = urljoin(self.base_url, f"{self._PATH_PREFIX}{path.lstrip('/')}")
        method = method.upper()
        # A generated method passes every header argument, set or not.
        headers = {k: v for k, v in (kw.pop("headers", None) or {}).items() if v is not None}
        if headers:
            kw["headers"] = headers
        if headers.get("If-Match") and method in RETRYABLE_METHODS and not headers.get("Idempotency-Key"):
            # Its retry would meet the version its own first attempt saved.
            headers |= one_write()
        keyed = bool(headers.get("Idempotency-Key"))
        attempts = self.retries + 1 if keyed or repeatable or method in RETRYABLE_METHODS else 1

        last: httpx.Response | None = None
        maybe_deleted = False
        for attempt in range(attempts):
            final = attempt == attempts - 1
            try:
                with connection_errors():
                    response = self._http.request(method, url, **kw)
            except ConnectionFailed as exc:
                if (
                    final
                    or not (keyed or repeatable or method in RESENT_METHODS)
                    or not isinstance(exc.__cause__, _DROPPED)
                ):
                    raise
                time.sleep(backoff(None, attempt))
                continue
            last = response
            if final or not self._retryable(response):
                break
            # A 429 was refused before anything was done. With a key the server replays its own first answer.
            maybe_deleted |= method == "DELETE" and not keyed and response.status_code >= 500
            time.sleep(backoff(response, attempt))

        assert last is not None  # noqa: S101 - the loop runs at least once
        if maybe_deleted and last.status_code == 404:
            return None
        if last.status_code >= 400:
            self._raise(last)
        if last.status_code in REDIRECT_STATUS:
            return _redirect(last)
        return _decode(last)

    def get(self, path: str, **kw: Any) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw: Any) -> Any:
        return self.request("POST", path, **kw)

    def patch(self, path: str, **kw: Any) -> Any:
        return self.request("PATCH", path, **kw)

    def delete(self, path: str, **kw: Any) -> Any:
        return self.request("DELETE", path, **kw)

    def blob_put(self, path: str, **kw: Any) -> httpx.Response:
        """PUT to a same-origin blob path, with this client's headers.

        For the RELATIVE presigned URLs a dev backend hands back
        (`/api/v1/storage/_dev/blob/…`). They are paths on our own origin and
        need the Bearer header; an absolute R2 link must not get it, and
        `files._blob_put` is where that fork lives. Raw response, not decoded:
        the caller wants the ETag header, and a blob PUT has no JSON body.
        """
        with connection_errors():
            return self._http.put(urljoin(self.base_url, path.lstrip("/")), **kw)

    # -- pagination --------------------------------------------------------

    def paginate(self, path: str, *, limit: int = 200, **kw: Any) -> Iterator[dict]:
        """Every row of a paged listing, one at a time.

        Safe to offer only since the ordering tiebreak landed on 2026-09-14,
        and it is worth knowing why. These listings ordered by ``-created_at``
        with no tiebreak, so two rows sharing a timestamp had no defined order
        between pages: walking the list could return one of them twice and the
        other never, and the "never" half was invisible to every client.
        ``-id`` breaks the tie on all six paged listings now, so a walk is a
        walk.

        The entry is M17 of the mobile app requirements, not of the findings
        register, which has its own unrelated M17.

        Not every listing pages the same way, and some do not page at all. The
        walk steps by the rows that came, not by ``limit``, because a listing may
        give fewer than it was asked for. A listing with a ``next_cursor``,
        ``next_before`` or ``next_after`` is followed by that. It ends when the
        listing says so (``has_more``, ``count``), on a page shorter than the one
        before, on an empty page, or when the same rows come again, which is
        what a listing without pages answers.
        """
        params = {**(kw.pop("params", {}) or {}), "limit": limit}
        step: dict[str, Any] = {"offset": 0}
        given = longest = 0
        first: set[str] | None = None
        while True:
            page = self.request("GET", path, params={**params, **step}, **kw)
            told = page if isinstance(page, dict) else {}
            rows = page if isinstance(page, list) else page.get("results", [])
            marker = next((name for name in MARKERS if f"next_{name}" in told), None)
            if marker:
                yield from rows
                where = told[f"next_{marker}"]
                if where is None or told.get("has_more") is False or step.get(marker) == where:
                    return
                step = {marker: where}
                continue
            if given and first is not None and told.get("offset") != given:
                if _same_rows(first, rows):
                    return
                first = None  # it does page
            yield from rows
            if not given:
                first = {_row_key(row) for row in rows}
            given += len(rows)
            if not rows or len(rows) > limit or _ended(told, given, short=len(rows) < longest):
                return
            longest = max(longest, len(rows))
            step = {"offset": given}

    def _retryable(self, response: httpx.Response) -> bool:
        if response.headers.get("Idempotent-Replay") == "true":
            # The stored first answer: asking again gives the same one.
            return False
        if response.status_code == 409:
            # The first attempt with this key is still running, and its answer is on the way.
            return _code(response) == "idempotency_in_progress"
        return response.status_code in RETRYABLE_STATUS

    def _error_class(self, status: int, code: str | None) -> type[FlowpyDiskError]:
        return BY_STATUS.get(status, FlowpyDiskError)

    # -- errors ------------------------------------------------------------

    def _raise(self, response: httpx.Response) -> None:
        code: str | None = None
        detail: Any = None
        try:
            body = response.json()
        except ValueError:
            # A proxy's HTML 502, a gateway timeout page. There is no envelope
            # to read, and inventing a code for it would make `.code` a value
            # the backend never sent.
            body = None
        if isinstance(body, dict):
            code = body.get("code")
            detail = body.get("detail", body.get("error", body))

        message = _readable(detail) or response.reason_phrase or f"HTTP {response.status_code}"
        cls = self._error_class(response.status_code, code)

        kw: dict[str, Any] = {
            "status": response.status_code,
            "code": code,
            "detail": detail,
            "response": response,
        }
        if cls is Throttled:
            raise Throttled(message, retry_after=retry_after(response), **kw)
        if cls is VersionConflict:
            kw["current"] = body.get("current") if isinstance(body, dict) else None
        if cls is FactNotCurrentError:
            kw["current_id"] = body.get("current_id") if isinstance(body, dict) else None
        for name in REPLY_FIELDS.get(cls, ()):
            kw[name] = body.get(name) if isinstance(body, dict) else None
        if cls is EstimateOverBalance:
            kw["estimate"] = body.get("estimate") if isinstance(body, dict) else None
        raise cls(message, **kw)


#: A connection that failed or was dropped. Not a request `httpx` itself refuses to send.
_DROPPED = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError)


def _ended(page: dict, given: int, *, short: bool) -> bool:
    """Whether a listing has no more rows after the ``given`` ones: in its own words, else by a ``short`` page."""
    if isinstance(page.get("has_more"), bool):
        return not page["has_more"]
    if isinstance(page.get("count"), int):
        return given >= page["count"]
    return short


def _row_key(row: Any) -> str:
    """What tells one row of a listing from another. Its id where it has one: a signed link in it changes each time."""
    if isinstance(row, dict) and row.get("id") is not None:
        row = [row.get("kind"), row.get("type"), row["id"]]
    return json.dumps(row, sort_keys=True, default=str)


def _same_rows(first: set[str], rows: list) -> bool:
    """Whether ``rows`` are the ``first`` page again, but for a few that came, went or moved meanwhile."""
    again = {_row_key(row) for row in rows}
    return 2 * len(first & again) > min(len(first), len(again))


def _code(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("code") if isinstance(body, dict) else None


class FlowpyDisk(_HttpClient):
    """A client for the one space its API key was made in.

        client = FlowpyDisk(api_key="fd_…")

    A key acts in its own space and nowhere else: a key made in your personal
    space acts there, a key made in a workspace acts in that workspace. To act
    in a workspace, mint a key in that workspace (Settings > API keys & webhooks).

    With no ``base_url`` it calls the region the key is from, which the key
    says (``fd_us_...``, ``fd_eu_...``, or no mark for India).

    There is no ``workspace`` argument (removed 2026-11-10, M3762). It sent a
    ``Workspace-Id`` header, and the server ignores that header for every API
    key, so a caller who passed it was told they acted in a workspace while
    acting in the key's own space.

    **There is no session-cookie mode**, and the absence is a decision rather
    than an omission - see SDK_PLAN §3. A program authenticates with an API key
    minted in Settings.
    """

    _PATH_PREFIX = "api/v1/"
    _MISSING_KEY = "api_key is required. Mint one in Settings > API keys & webhooks."

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if base_url is None:
            base_url = address_for(api_key, DEFAULT_BASE_URL)
        super().__init__(api_key, base_url=base_url, timeout=timeout, retries=retries, transport=transport)
        # One attribute per tag in the spec: client.storage, client.tables, …
        # Built from the generated map rather than written out, so a new tag
        # arrives with the regeneration and no edit here - which is the whole
        # point of the layer being generated.
        for attr, cls in NAMESPACES.items():
            setattr(self, attr, cls(self))
        # A renamed tag keeps its older name as the same object, so
        # `client.ai_units is client.credits` (M4030). No warning: the older
        # name is promised, and the README says which one is current.
        for older, now in ALIASES.items():
            setattr(self, older, getattr(self, now))
        # The hand-written layer, over the top. `files` deliberately SHADOWS
        # nothing: the generated storage namespace keeps every endpoint, and
        # this adds the one call that is several endpoints (SDK_PLAN §4).
        self.files = Files(self)
        # "Index this file" for held files, one selector at a time (P7).
        self.index = Index(self)


def _readable(detail: Any) -> str:
    """A sentence, from whichever shape the backend used.

    Three shapes reach here and only one of them reads well on its own:

        {"detail": "File exceeds the 20 GB per-file limit."}   -> the string
        {"name": ["Ensure this field has no more than 255…"]}  -> DRF's field errors
        {}                                                      -> nothing at all

    The middle one is a serializer refusal, and it is common - the quickstart
    hit it on its first real run against a live server. Left alone it reaches
    the caller as `{'name': ['Ensure this field has…']}`, a dict repr in an
    exception message, which is the kind of thing that makes an SDK feel like
    a thin wrapper over `requests`. Flattened it is "name: Ensure this field
    has no more than 255 characters." and needs no explanation.
    """
    if not detail:
        return ""
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return "; ".join(_readable(d) for d in detail if d)
    if isinstance(detail, dict):
        return "; ".join(f"{field}: {_readable(problem)}" for field, problem in detail.items() if problem)
    return str(detail)


#: Media types that are text although they are not `text/*`: JSON Lines, one
#: JSON document per line (`memory.list_export()`, M8031).
_TEXT_TYPES = frozenset({"application/x-ndjson", "application/jsonl"})


def _decode(response: httpx.Response) -> Any:
    """The body of a successful reply, in the shape its Content-Type names.

    - no body, or 204: None
    - JSON (`application/json`, any `+json` type, or no type named): decoded
    - `text/*` and JSON Lines: the text, as sent (CSV, Markdown, M8031)
    - anything else, `image/*` included (M1008): the bytes, exactly as sent

    Decoding every body as JSON is what made the CSV, Markdown and JSON Lines
    downloads raise.
    """
    if response.status_code == 204 or not response.content:
        return None
    media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if not media or media == "application/json" or media.endswith("+json"):
        return response.json()
    if media.startswith("text/") or media in _TEXT_TYPES:
        return response.text
    return response.content


def _redirect(response: httpx.Response) -> dict:
    """A redirect's target, handed back rather than followed (M8299).

    Seven operations answer 302 to a presigned link (a file's raw bytes, a
    project or chat attachment, canvas images, ...). Returned as
    ``{"download_url": <Location>}``, the shape MCP's
    `get_project_attachment_download_url` returns. Not followed: the caller
    decides whether to fetch the bytes, and a presigned link must not be sent
    this client's Bearer header. A redirect with no ``Location`` is a broken
    reply and is raised, because None would read as "nothing there".
    """
    location = response.headers.get("Location")
    if location:
        return {"download_url": location}
    raise FlowpyDiskError(
        f"HTTP {response.status_code} redirect without a Location header",
        status=response.status_code,
        response=response,
    )
