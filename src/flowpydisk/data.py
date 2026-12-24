"""`flowpydisk.Data`: the client for the developer data API.

    from flowpydisk import Data

    data = Data(api_key="fdd_...")          # a developer key, not an app key
    ws = data.workspaces.create("Acme", external_ref="cust-1")
    data.collections.put(ws["id"], "orders", "store")
    data.records.put(ws["id"], "orders", "o-1", {"total": 5}, tags=["new"])
    data.workspaces.wait_until_ready(ws["id"])   # storage is made in the background
    data.files.upload(ws["id"], "report.pdf")

One SDK, two clients: `FlowpyDisk` (also `App`) is the app API, `Data` is this.
They share the transport (`_HttpClient`): auth, retries, error raising. The
data API lives at ``/data/v1`` and shares nothing else with the app API.

Every public method below is named in ``OPERATION_METHODS`` against the spec's
operationId, and `tests/test_generated.py` holds that map to
``docs/api/data-openapi.yaml``: a spec operation with no method here fails, unless
it is listed in ``CONSOLE_ONLY``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import httpx

from ._client import DEFAULT_RETRIES, DEFAULT_TIMEOUT, _HttpClient
from ._errors import BY_DATA_CODE, BY_STATUS, FlowpyDiskError
from ._paths import seg
from .data_backups import DataBackups
from .data_files import UNSET, DataFiles, _Unset

DEFAULT_DATA_BASE_URL = "https://app.flowpydisk.com/data/v1"

#: spec operationId -> the method that covers it.
OPERATION_METHODS = {
    "data_get_me": "me",
    "data_get_credits": "credits",
    "data_get_usage": "usage",
    "data_list_workspaces": "workspaces.list",
    "data_create_workspaces": "workspaces.create",
    "data_get_workspaces": "workspaces.get",
    "data_update_workspaces": "workspaces.rename",
    "data_delete_workspaces": "workspaces.delete",
    "data_list_collections": "collections.list",
    "data_get_collections": "collections.get",
    "data_update_collections": "collections.put",
    "data_delete_collections": "collections.delete",
    "data_patch_collections": "collections.set_index",
    "data_create_collections_index": "collections.index",
    "data_list_records": "records.list",
    "data_create_records": "records.create",
    "data_create_records_batch": "records.batch",
    "data_get_records": "records.get",
    "data_update_records": "records.put",
    "data_delete_records": "records.delete",
    "data_list_files": "files.list",
    "data_create_files": "files.begin",
    "data_get_files": "files.get",
    "data_update_files": "files.update",
    "data_delete_files": "files.delete",
    "data_create_files_complete": "files.complete",
    "data_create_files_restore": "files.restore",
    "data_create_files_download_link": "files.download_link",
    "data_create_files_index": "files.index",
    "data_delete_files_index": "files.forget_index",
    "data_create_workspaces_index": "workspaces.index",
    "data_get_workspaces_index": "workspaces.index_status",
    "data_create_workspaces_search": "search",
    "data_list_workspaces_memories": "memories.list",
    "data_get_workspaces_memories": "memories.get",
    "data_update_workspaces_memories": "memories.update",
    "data_delete_workspaces_memories": "memories.delete",
    "data_create_workspaces_memories_search": "memories.search",
    "data_create_workspaces_memories_extract": "memories.extract",
    "data_list_backups": "backups.list_all",
    "data_list_workspace_backups": "backups.list",
    "data_get_workspace_backups": "backups.get",
    "data_create_workspace_backups_download_link": "backups.download_link",
}

#: Operations only the developer console's sign-in can call, so a key never can.
CONSOLE_ONLY = frozenset(
    {
        "data_create_invites_accept",
        "data_create_account_owner_transfer",
        "data_create_credits_topup",
        "data_get_billing_profile",
        "data_put_billing_profile",
        "data_list_billing_invoices",
        "data_get_billing_invoice_pdf",
    }
)

#: Public methods that are conveniences over listed operations, not operations.
HELPERS = frozenset(
    {
        "workspaces.set_indexing",
        "workspaces.set_facts",
        "workspaces.iter",
        "workspaces.wait_until_ready",
        "records.iter",
        "files.iter",
        "files.upload",
    }
)

#: Storage statuses that waiting never turns into ``ready``: given up at once (M8973).
STORAGE_NEVER_READY = frozenset({"failed", "none", "removed"})

MODES = ("store", "sync")


def _versions(if_version: int | None, version: int | None) -> None:
    if if_version is not None and version is not None:
        raise ValueError("Pass if_version (store collections) or version (sync collections), not both.")


def _idem(key: str | None) -> dict:
    """The ``Idempotency-Key`` header for a create, or none. A keyed call is retried by the client."""
    return {"Idempotency-Key": key} if key else {}


class Workspaces:
    def __init__(self, client: Data):
        self._c = client

    def list(self, page: int | None = None, page_size: int | None = None) -> dict:
        """One page: ``{results, count, page, page_size, next_page}``."""
        params = {k: v for k, v in (("page", page), ("page_size", page_size)) if v is not None}
        return self._c.request("GET", "workspaces", params=params)

    def iter(self, page_size: int | None = None) -> Iterator[dict]:
        """Every workspace, following ``next_page`` until it is null."""
        page: int | None = 1
        while page is not None:
            body = self.list(page=page, page_size=page_size)
            yield from body.get("results", [])
            page = body.get("next_page")

    def create(self, label: str, external_ref: str | None = None, *, idempotency_key: str | None = None) -> dict:
        """A new workspace. With ``idempotency_key`` the call is retried and still makes one (M8972)."""
        body: dict[str, Any] = {"label": label}
        if external_ref is not None:
            body["external_ref"] = external_ref
        return self._c.request("POST", "workspaces", json=body, headers=_idem(idempotency_key))

    def get(self, workspace_id: str) -> dict:
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}")

    def wait_until_ready(self, workspace_id: str, *, timeout: float = 60.0, interval: float = 1.0) -> dict:
        """Poll `get` until the workspace's ``storage.status`` is ``ready``, and return the workspace (M8973).

        A new workspace's storage is made in the background, usually in under 30 s, and a file call before then
        is refused 409 ``storage_not_ready``. This waits ``interval`` seconds between reads, never past
        ``timeout``. It raises `FlowpyDiskError` with ``code`` ``storage_not_ready`` and the last workspace read
        as ``detail``: at once on ``failed``, ``none`` or ``removed`` (waiting will not help), and on timeout
        (``detail["storage"]["status"]`` is then still ``pending``). Any other status is waited on. An API error
        on the read (a 404, say) is raised as it came."""
        if timeout < 0:
            raise ValueError("timeout must be 0 or more seconds.")
        if interval <= 0:
            raise ValueError("interval must be more than 0 seconds.")
        deadline = time.monotonic() + timeout
        while True:
            ws = self.get(workspace_id)
            status = (ws.get("storage") or {}).get("status")
            if status == "ready":
                return ws
            if status in STORAGE_NEVER_READY:
                raise FlowpyDiskError(
                    f"Workspace {workspace_id} storage is {status}, so it will not become ready.",
                    code="storage_not_ready",
                    detail=ws,
                )
            left = deadline - time.monotonic()
            if left <= 0:
                raise FlowpyDiskError(
                    f"Workspace {workspace_id} storage was not ready within {timeout:g} s (status {status}).",
                    code="storage_not_ready",
                    detail=ws,
                )
            time.sleep(min(interval, left))

    def rename(self, workspace_id: str, label: str) -> dict:
        return self._c.request("PATCH", f"workspaces/{seg(workspace_id)}", json={"label": label})

    def set_indexing(
        self, workspace_id: str, *, enabled: bool | None = None, types: dict[str, bool | None] | None = None
    ) -> dict:
        """Change the workspace's indexing settings. Only what is given changes.

        ``enabled`` is the workspace switch (a new workspace starts off). ``types`` maps documents, images,
        audio or video to True, False or None (follow the switch). A file's own setting beats its type's, which
        beats the workspace's. Turning audio or video on raises a 422 (``indexing_unavailable``). Turning
        indexing off keeps what is indexed and stops new indexing. The answer is the workspace, with ``indexing``."""
        body: dict[str, Any] = {}
        if enabled is not None:
            body["enabled"] = enabled
        if types is not None:
            body["types"] = types
        return self._c.request("PATCH", f"workspaces/{seg(workspace_id)}", json={"indexing": body})

    def set_facts(self, workspace_id: str, enabled: bool) -> dict:
        """Turn fact extraction on or off for the workspace (a new workspace starts off). Turning it on needs the
        ``facts`` capability (403 ``capability_off``) and applies from that moment: only passages written after it
        are read, and ``memories.extract`` reads what is already indexed. Turning it off keeps the facts and stops
        new extraction. The answer is the workspace, with ``facts_enabled``."""
        return self._c.request("PATCH", f"workspaces/{seg(workspace_id)}", json={"facts_enabled": enabled})

    def index(self, workspace_id: str, file_ids: list[str]) -> dict:
        """Index these files now (at most 500), whatever the settings say: ``{results, queued}``, one result
        per file (``queued``, ``already_indexed``, ``not_ready``, ``not_supported`` or ``not_found``).
        Each file's own setting becomes on. Asking twice indexes a file once. Refused (402) with no credits."""
        return self._c.request("POST", f"workspaces/{seg(workspace_id)}/index", json={"file_ids": list(file_ids)})

    def index_status(self, workspace_id: str) -> dict:
        """Where the workspace's index stands: ``{indexing, files, records}``, the files and records counted by
        index state (``not_indexed``, ``pending``, ``running``, ``indexed``, ``needs_credits``, ``failed``,
        ``skipped``). ``needs_credits`` means the text is searchable by keyword and the vectors wait for credits."""
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/index")

    def delete(self, workspace_id: str) -> None:
        """Soft delete: it leaves lists at once and frees its plan slot."""
        return self._c.request("DELETE", f"workspaces/{seg(workspace_id)}")


class Collections:
    def __init__(self, client: Data):
        self._c = client

    def put(self, workspace_id: str, name: str, mode: str, *, index: dict | None = None) -> dict:
        """Create it, or confirm it exists in the same mode (``store`` or ``sync``).

        ``index`` is the record indexing, ``{enabled, fields, title_field}`` (see `set_index`), applied on create
        and changed on an existing collection when given."""
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, not {mode!r}.")
        body: dict[str, Any] = {"mode": mode}
        if index is not None:
            body["index"] = index
        return self._c.request("PUT", f"workspaces/{seg(workspace_id)}/collections/{seg(name)}", json=body)

    def set_index(
        self,
        workspace_id: str,
        name: str,
        *,
        enabled: bool | None = None,
        fields: list[str] | None = None,
        title_field: str | _Unset | None = UNSET,
    ) -> dict:
        """Change the collection's record indexing (off by default). Only what is given changes.

        While ``enabled``, a record written (put, or applied by sync) is indexed after the write and a delete
        removes its index. ``fields`` names what is indexed in order (at most 20, a dotted name reaches into
        nested objects), an empty list indexes the whole record. ``title_field`` names the field a hit's title
        comes from (None clears it). Turning it on indexes nothing that exists: use `index`. Turning it off keeps
        what is indexed and stops new indexing. The answer is the collection."""
        body: dict[str, Any] = {}
        if enabled is not None:
            body["enabled"] = enabled
        if fields is not None:
            body["fields"] = fields
        if not isinstance(title_field, _Unset):
            body["title_field"] = title_field
        return self._c.request("PATCH", f"workspaces/{seg(workspace_id)}/collections/{seg(name)}", json={"index": body})

    def index(
        self,
        workspace_id: str,
        name: str,
        *,
        external_ids: list[str] | None = None,
        all: bool = False,
    ) -> dict:
        """Index records that already exist: up to 500 ``external_ids``, or ``all=True`` for every live record
        (paged by background tasks). ``{results, queued, all}``. The collection's indexing must be on (409
        ``collection_index_off``), and there must be credits (402)."""
        body: dict[str, Any] = {"all": True} if all else {"external_ids": list(external_ids or [])}
        return self._c.request("POST", f"workspaces/{seg(workspace_id)}/collections/{seg(name)}/index", json=body)

    def list(self, workspace_id: str) -> dict:
        """``{results: [collection, ...]}``."""
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/collections")

    def get(self, workspace_id: str, name: str) -> dict:
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/collections/{seg(name)}")

    def delete(self, workspace_id: str, name: str) -> None:
        return self._c.request("DELETE", f"workspaces/{seg(workspace_id)}/collections/{seg(name)}")


class Records:
    def __init__(self, client: Data):
        self._c = client

    @staticmethod
    def _base(workspace_id: str, collection: str) -> str:
        return f"workspaces/{seg(workspace_id)}/collections/{seg(collection)}/records"

    def put(
        self,
        workspace_id: str,
        collection: str,
        external_id: str,
        data: dict,
        *,
        tags: list[str] | None = None,
        if_version: int | None = None,
        version: int | None = None,
    ) -> dict:
        """Create or replace. ``if_version`` is for store collections, ``version`` for sync."""
        _versions(if_version, version)
        body: dict[str, Any] = {"data": data}
        if tags is not None:
            body["tags"] = tags
        if if_version is not None:
            body["if_version"] = if_version
        if version is not None:
            body["version"] = version
        return self._c.request("PUT", f"{self._base(workspace_id, collection)}/{seg(external_id)}", json=body)

    def create(
        self,
        workspace_id: str,
        collection: str,
        data: dict,
        *,
        tags: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """A record with a server-made id (store collections only).

        With ``idempotency_key`` the call is retried and still makes one record (M8972)."""
        body: dict[str, Any] = {"data": data}
        if tags is not None:
            body["tags"] = tags
        return self._c.request("POST", self._base(workspace_id, collection), json=body, headers=_idem(idempotency_key))

    def get(self, workspace_id: str, collection: str, external_id: str) -> dict:
        return self._c.request("GET", f"{self._base(workspace_id, collection)}/{seg(external_id)}")

    def delete(
        self,
        workspace_id: str,
        collection: str,
        external_id: str,
        *,
        if_version: int | None = None,
        version: int | None = None,
    ) -> dict:
        _versions(if_version, version)
        params = {k: v for k, v in (("if_version", if_version), ("version", version)) if v is not None}
        return self._c.request("DELETE", f"{self._base(workspace_id, collection)}/{seg(external_id)}", params=params)

    def list(
        self,
        workspace_id: str,
        collection: str,
        *,
        tags: list[str] | None = None,
        where: dict[str, Any] | None = None,
        updated_since: str | datetime | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        include_deleted: bool = False,
    ) -> dict:
        """One page: ``{results, next_cursor}``. ``where`` keys match top-level fields."""
        params: list[tuple[str, str]] = [("tag", t) for t in tags or []]
        # JSON-encode every value so "5" stays a string and 5 a number.
        params += [(f"where.{k}", json.dumps(v)) for k, v in (where or {}).items()]
        if updated_since is not None:
            params.append(
                ("updated_since", updated_since.isoformat() if isinstance(updated_since, datetime) else updated_since)
            )
        if limit is not None:
            params.append(("limit", str(limit)))
        if cursor is not None:
            params.append(("cursor", cursor))
        if include_deleted:
            params.append(("include_deleted", "true"))
        return self._c.request("GET", self._base(workspace_id, collection), params=params)

    def iter(self, workspace_id: str, collection: str, **filters: Any) -> Iterator[dict]:
        """Every matching record, following ``next_cursor``. ``filters`` are `list`'s."""
        cursor: str | None = filters.pop("cursor", None)
        while True:
            page = self.list(workspace_id, collection, cursor=cursor, **filters)
            yield from page.get("results", [])
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def batch(
        self, workspace_id: str, collection: str, items: list[dict], *, idempotency_key: str | None = None
    ) -> dict:
        """Apply sync writes, each on its own: ``{results: [...]}``, one per item.

        With ``idempotency_key`` the call is retried and the first answer replayed (M8972)."""
        return self._c.request(
            "POST",
            f"{self._base(workspace_id, collection)}/batch",
            json={"items": items},
            headers=_idem(idempotency_key),
        )


class Memories:
    """Facts read from a workspace's indexed files and records (the ``memories`` of the API). Every call needs the
    ``facts`` capability."""

    def __init__(self, client: Data):
        self._c = client

    def list(
        self,
        workspace_id: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        item_id: str | None = None,
        file_id: str | None = None,
        include_superseded: bool | None = None,
    ) -> dict:
        """One page of current facts, oldest first: ``{results, next_cursor, has_more}``. Each fact has its
        ``sources`` (the file or record, the passage and the quote) and ``said_on``, the ``Session date:`` its source
        opens with (the earliest of several, ``None`` when none), with ``said_last`` only when its sources name more
        than one day. ``item_id`` or ``file_id`` keeps facts with a source there. Superseded versions are hidden unless ``include_superseded``. A read key may call it."""
        params = {
            k: v
            for k, v in (
                ("limit", limit),
                ("cursor", cursor),
                ("item_id", item_id),
                ("file_id", file_id),
                ("include_superseded", None if include_superseded is None else str(include_superseded).lower()),
            )
            if v is not None
        }
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/memories", params=params)

    def iter(self, workspace_id: str, **filters: Any) -> Iterator[dict]:
        """Every fact, following ``next_cursor`` until it is null. ``filters`` are those of ``list``."""
        cursor = None
        while True:
            page = self.list(workspace_id, cursor=cursor, **filters)
            yield from page.get("results", [])
            cursor = page.get("next_cursor")
            if cursor is None:
                return

    def get(self, workspace_id: str, fact_id: str) -> dict:
        """One fact by id, any version of it (a superseded one is still readable here, a deleted one is not)."""
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/memories/{seg(fact_id)}")

    def update(
        self,
        workspace_id: str,
        fact_id: str,
        *,
        statement: str | None = None,
        subject: str | None = None,
        valid_from: str | datetime | _Unset | None = UNSET,
        valid_to: str | datetime | _Unset | None = UNSET,
    ) -> dict:
        """Edit a fact: answers the new version, a new ``id`` and ``version`` in the same ``lineage_id``, with the same
        sources. The old version becomes ``superseded``. Only what is given is sent: a date left out stays, and None
        clears it. A date is an ISO 8601 string or a ``datetime``.

        Only the current version can be edited: an older id raises `FactNotCurrentError` (a
        `FlowpyDiskError`, 409, code ``fact_not_current``), and ``err.current_id`` is the version to edit. A statement is
        at most 2,000 characters (more is a 400 `InvalidRequest`). An edit and a delete cost one record write each, which
        has no price today, so an edit pays only the embedding of its new statement and a delete is free. An edit that
        changes nothing costs none. When nothing would
        change the fact comes back as it is. A read key cannot call it."""
        body: dict[str, Any] = {k: v for k, v in (("statement", statement), ("subject", subject)) if v is not None}
        for name, value in (("valid_from", valid_from), ("valid_to", valid_to)):
            if not isinstance(value, _Unset):
                body[name] = value.isoformat() if isinstance(value, datetime) else value
        return self._c.request("PATCH", f"workspaces/{seg(workspace_id)}/memories/{seg(fact_id)}", json=body)

    def delete(self, workspace_id: str, fact_id: str) -> None:
        """Delete a fact, every version of it, whichever version ``fact_id`` names. It leaves every read at once.
        A later read of its file or record does not bring it back. Deleting it again raises `NotFound`."""
        return self._c.request("DELETE", f"workspaces/{seg(workspace_id)}/memories/{seg(fact_id)}")

    def search(
        self,
        workspace_id: str,
        query: str,
        *,
        mode: str | None = None,
        limit: int | None = None,
        kinds: list[str] | None = None,
        collections: list[str] | None = None,
        file_ids: list[str] | None = None,
        include_superseded: bool | None = None,
        min_score: float | None = None,
        fold: bool | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Search facts: ``{results, mode}``, each hit ``{score, fact, folded}``. The same request as ``Data.search``.

        ``semantic`` is charged in credits and is a 402 at zero credits. ``auto`` (default) at zero runs as
        ``keyword`` and the returned ``mode`` says which ran. A fact waiting for its vector is found by keyword.
        The filters keep facts with a source in those files, collections or kinds. No relevance floor unless
        ``min_score`` (0 to 1) is given, which drops meaning hits under it and never a keyword hit.
        Near-identical facts fold by default: a hit of the same subject whose vector is at least 0.95 alike and
        whose statement has the same numbers, dates, names and negation folds into the better ranked one, which
        lists it in ``folded`` (``{id, statement}``), and the list is filled to ``limit`` (1 to 200, default 10) from the next distinct
        facts. ``fold=False`` returns every hit with no ``folded`` field. A read key may call it."""
        body: dict[str, Any] = {"query": query}
        for key, value in (
            ("mode", mode),
            ("limit", limit),
            ("include_superseded", include_superseded),
            ("min_score", min_score),
            ("fold", fold),
        ):
            if value is not None:
                body[key] = value
        flt = {
            k: v for k, v in (("kinds", kinds), ("collections", collections), ("file_ids", file_ids)) if v is not None
        }
        if flt:
            body["filter"] = flt
        return self._c.request(
            "POST", f"workspaces/{seg(workspace_id)}/memories/search", json=body, headers=_idem(idempotency_key)
        )

    def extract(
        self,
        workspace_id: str,
        *,
        file_ids: list[str] | None = None,
        collection: str | None = None,
        external_ids: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Read already indexed files and records for facts now (at most 500 in all): ``{results, queued}``, one
        result per item (``queued``, ``already_extracted``, ``not_indexed`` or ``not_found``). Reads items that were
        skipped (no price yet) or waiting for credits too. Needs ``facts_enabled`` on (409 ``facts_off``) and credits
        (402 at zero), and a read_write key."""
        body: dict[str, Any] = {}
        if file_ids is not None:
            body["file_ids"] = list(file_ids)
        if collection is not None:
            body["collection"] = collection
        if external_ids is not None:
            body["external_ids"] = list(external_ids)
        return self._c.request(
            "POST", f"workspaces/{seg(workspace_id)}/memories/extract", json=body, headers=_idem(idempotency_key)
        )


class Data(_HttpClient):
    """A client for the developer data API, authenticated with a developer key.

        data = Data(api_key="fdd_...")

    Not interchangeable with `FlowpyDisk`: an app key (``fd_...``) is refused
    here and a developer key is refused there.
    """

    _MISSING_KEY = "api_key is required. Make a developer key in the developer console."

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_DATA_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(api_key, base_url=base_url, timeout=timeout, retries=retries, transport=transport)
        self.workspaces = Workspaces(self)
        self.collections = Collections(self)
        self.records = Records(self)
        self.memories = Memories(self)
        self.files = DataFiles(self)
        self.backups = DataBackups(self)

    def __repr__(self) -> str:
        return f"<Data base_url={self.base_url!r}>"

    def me(self) -> dict:
        """The account, plan, credit balance (`credits`), workspace usage and this credential."""
        return self.request("GET", "me")

    def credits(self, *, limit: int | None = None) -> dict:
        """The credit balance, the newest ledger rows, the packs on sale and the storage used and free."""
        params = {} if limit is None else {"limit": limit}
        return self.request("GET", "credits", params=params)

    def usage(self, *, date_from: str | None = None, date_to: str | None = None) -> dict:
        """Storage, tokens, compute and credits spent over a period (`date_from` inclusive, `date_to` exclusive, UTC dates, at most 366 days, default this month so far)."""
        params = {k: v for k, v in (("from", date_from), ("to", date_to)) if v is not None}
        return self.request("GET", "usage", params=params)

    def search(
        self,
        workspace_id: str,
        query: str,
        *,
        mode: str | None = None,
        limit: int | None = None,
        kinds: list[str] | None = None,
        collections: list[str] | None = None,
        file_ids: list[str] | None = None,
        full_text: bool | None = None,
        min_score: float | None = None,
        include_facts: bool | None = None,
        facts_limit: int | None = None,
        fold: bool | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Search what is indexed in a workspace: ``{results, mode}``, each hit ``{score, item, passage}``.

        ``mode`` is ``auto`` (default, words and meaning fused), ``keyword`` (free) or ``semantic``. Meaning
        search is charged in credits and ``semantic`` is a 402 at zero credits. ``auto`` at zero runs as
        ``keyword`` and the returned ``mode`` says which ran.
        ``file_ids`` narrows files and ``collections`` narrows records (naming both searches either), ``kinds``
        (``data_file``, ``record``) narrows what is left. ``limit`` is 1 to 50, default 10.
        Each passage text is cut to 600 characters unless ``full_text`` is ``True``, which returns it whole.
        There is no relevance floor: the top ``limit`` hits come back by rank. ``min_score`` (0 to 1) drops
        meaning hits under that similarity, in ``semantic`` and in the meaning half of ``auto``. Keyword hits
        have no similarity and are never dropped by it. A read key may call it.
        ``include_facts=True`` also returns the workspace's facts for the same question as ``facts`` (hits as
        ``memories.search`` returns them, ``facts_limit`` 1 to 200, default 10, ``fold`` as there), on one
        embedded query and one charge. It needs the ``facts`` capability."""
        body: dict[str, Any] = {"query": query}
        for key, value in (
            ("mode", mode),
            ("limit", limit),
            ("full_text", full_text),
            ("min_score", min_score),
            ("include_facts", include_facts),
            ("facts_limit", facts_limit),
            ("fold", fold),
        ):
            if value is not None:
                body[key] = value
        flt = {
            k: v for k, v in (("kinds", kinds), ("collections", collections), ("file_ids", file_ids)) if v is not None
        }
        if flt:
            body["filter"] = flt
        return self.request("POST", f"workspaces/{seg(workspace_id)}/search", json=body, headers=_idem(idempotency_key))

    def _error_class(self, status: int, code: str | None) -> type[FlowpyDiskError]:
        return BY_DATA_CODE.get(code or "") or BY_STATUS.get(status, FlowpyDiskError)
