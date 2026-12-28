"""`data.files`: developer data files (``/data/v1/workspaces/{id}/files``).

    ws = data.workspaces.create("Acme")
    f = data.files.upload(ws["id"], "report.pdf", tags=["q4"])     # begin, PUT, complete
    link = data.files.download_link(ws["id"], f["id"])             # {url, expires_in}

`upload` is the three steps in one call. They are also public (`begin`, then your own PUT to
``upload_url``, then `complete`) for a caller who streams from somewhere else. The PUT goes to the
presigned URL without this client's key: that URL is signed into itself and belongs to the storage
service. A failed PUT raises and leaves the file `pending`, and a pending file nobody completes is
removed after a day. Retry with the same ``external_ref`` and the server answers the same file again.

`replace` gives a file new bytes, in the same three steps (`begin_replace`, your PUT, `complete_replace`). The version
that was there is removed for good within about a day and cannot be restored.
"""

from __future__ import annotations

import mimetypes
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from ._errors import FlowpyDiskError, connection_errors, upload_errors
from ._paths import seg

if TYPE_CHECKING:
    from .data import Data

#: One PUT of the whole body. Explicit, never None: a half-open socket must not hold a process forever.
PUT_TIMEOUT = 900.0
CHUNK = 1024 * 1024
DEFAULT_CONTENT_TYPE = "application/octet-stream"


def _chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            yield chunk


class _Unset:
    """Marks an argument that was not given, because None is a value for ``index`` (follow the settings)."""


UNSET = _Unset()


def _content(source: str | Path | bytes) -> tuple[bytes | Iterator[bytes], int]:
    """The bytes to send, a file's in pieces, and how many there are."""
    if isinstance(source, (bytes, bytearray)):
        return bytes(source), len(source)
    path = Path(source)
    return _chunks(path), path.stat().st_size


def _put(upload_url: str, content: bytes | Iterator[bytes], size: int, content_type: str) -> None:
    """Send the bytes to the presigned URL, without this client's key."""
    with upload_errors(), connection_errors():
        response = httpx.put(
            upload_url,
            content=content,
            headers={"Content-Type": content_type, "Content-Length": str(size)},
            timeout=PUT_TIMEOUT,
        )
    if response.status_code >= 400:
        raise FlowpyDiskError(
            f"The storage service refused the upload ({response.status_code}).",
            status=response.status_code,
            response=response,
        )


class DataFiles:
    def __init__(self, client: Data):
        self._c = client

    @staticmethod
    def _base(workspace_id: str) -> str:
        return f"workspaces/{seg(workspace_id)}/files"

    def _one(self, workspace_id: str, file_id: str) -> str:
        return f"{self._base(workspace_id)}/{seg(file_id)}"

    def begin(
        self,
        workspace_id: str,
        name: str,
        size_bytes: int,
        *,
        content_type: str | None = None,
        external_ref: str | None = None,
        tags: list[str] | None = None,
        metadata: dict | None = None,
        scope: dict | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Start an upload: ``{file, upload_url}``. PUT exactly ``size_bytes`` of ``content_type`` to the URL.

        ``scope`` says who may read the file, ``{"boundary": "account:42", "visible_to": ["user:7"]}``, and must
        be sent in a workspace that requires scopes, with at least one label in ``visible_to``. With ``idempotency_key`` the call is retried and still starts one upload (M8972)."""
        body: dict[str, Any] = {"name": name, "size_bytes": size_bytes}
        for key, value in (
            ("content_type", content_type),
            ("external_ref", external_ref),
            ("tags", tags),
            ("metadata", metadata),
            ("scope", scope),
        ):
            if value is not None:
                body[key] = value
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        return self._c.request("POST", self._base(workspace_id), json=body, headers=headers)

    def complete(self, workspace_id: str, file_id: str) -> dict:
        """Mark an uploaded file ``ready``. Safe to repeat, so it is sent again after a 429, a 5xx or a dropped
        connection."""
        return self._c.request("POST", f"{self._one(workspace_id, file_id)}/complete", repeatable=True)

    def upload(
        self,
        workspace_id: str,
        source: str | Path | bytes,
        *,
        name: str | None = None,
        content_type: str | None = None,
        external_ref: str | None = None,
        tags: list[str] | None = None,
        metadata: dict | None = None,
        scope: dict | None = None,
    ) -> dict:
        """Begin, PUT the bytes, complete: the ready file. ``source`` is a path or the bytes themselves.

        A path supplies ``name`` (its file name) and ``content_type`` (guessed from it). Bytes need ``name``."""
        if isinstance(source, (bytes, bytearray)):
            if not name:
                raise ValueError("name is required when uploading bytes.")
        else:
            name = name or Path(source).name
        content, size = _content(source)
        content_type = content_type or mimetypes.guess_type(name)[0] or DEFAULT_CONTENT_TYPE
        ticket = self.begin(
            workspace_id,
            name,
            size,
            content_type=content_type,
            external_ref=external_ref,
            tags=tags,
            metadata=metadata,
            scope=scope,
        )
        _put(ticket["upload_url"], content, size, content_type)
        done = self.complete(workspace_id, ticket["file"]["id"])
        if done.get("content_withheld") and not ticket["file"].get("content_withheld"):
            # Completing a file is a write on one that is there already, so its reply holds the states only. Its
            # content is what this call just began.
            done = {**ticket["file"], **{k: v for k, v in done.items() if k != "content_withheld"}}
        return done

    def begin_replace(
        self,
        workspace_id: str,
        file_id: str,
        size_bytes: int,
        *,
        content_type: str | None = None,
        name: str | None = None,
        if_version: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Start to replace a file's bytes: ``{file, replacement, upload_url, note}``. PUT exactly ``size_bytes`` of the
        content type to the URL, then `complete_replace` with ``replacement["id"]``. The file is as it was until then.

        ``content_type`` and ``name`` stay the file's own when left out. In a workspace that requires scopes, a client that
        does not read as somebody who sees the file (`Data.as_reader`) must pass ``content_type``, and ``replacement``
        then does not repeat it. With ``if_version`` a file at another version raises `VersionConflict`, here or at the
        end. Beginning another closes this one."""
        given = (("content_type", content_type), ("name", name), ("if_version", if_version))
        body = {"size_bytes": size_bytes, **{k: v for k, v in given if v is not None}}
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        return self._c.request("POST", f"{self._one(workspace_id, file_id)}/replace", json=body, headers=headers)

    def complete_replace(self, workspace_id: str, file_id: str, replacement_id: str) -> dict:
        """Give the file the bytes that were sent: ``{file, replaced}``. Safe to repeat, so it is
        sent again after a 429, a 5xx or a dropped connection.

        **The version that was there is removed for good within about a day and cannot be restored.** ``replaced`` is False
        when the bytes and their type are the ones the file already had: nothing is charged then. Raises
        `ReplacementClosed` when a newer one was begun or this one is over a day old. The file was not changed by it."""
        return self._c.request(
            "POST",
            f"{self._one(workspace_id, file_id)}/replace/complete",
            json={"replacement_id": replacement_id},
            repeatable=True,
        )

    def replace(
        self,
        workspace_id: str,
        file_id: str,
        source: str | Path | bytes,
        *,
        content_type: str | None = None,
        name: str | None = None,
        if_version: int | None = None,
    ) -> dict:
        """Give a file new bytes in one call: begin, PUT, complete. Answers ``{file, replaced}``.

        The file keeps its id, ``external_ref``, tags, metadata, scope and links, and is indexed again when it was. **The
        version that was there is removed for good within about a day and cannot be restored**: `restore` brings back a
        deleted file, never a replaced version. Until the platform turns this on it raises ``not_found``.

        ``source`` is a path or the bytes. A path supplies ``content_type`` (guessed from its name), and never the file's
        ``name``. For bytes, or when nothing can be guessed, the file's own type stays."""
        if content_type is None and not isinstance(source, (bytes, bytearray)):
            content_type = mimetypes.guess_type(Path(source).name)[0]
        content, size = _content(source)
        ticket = self.begin_replace(
            workspace_id, file_id, size, content_type=content_type, name=name, if_version=if_version
        )
        new = ticket["replacement"]
        # Left out of the reply only for a caller who had to send it.
        _put(ticket["upload_url"], content, size, new.get("content_type") or content_type or DEFAULT_CONTENT_TYPE)
        return self.complete_replace(workspace_id, file_id, new["id"])

    def get(self, workspace_id: str, file_id: str) -> dict:
        return self._c.request("GET", self._one(workspace_id, file_id))

    def list(
        self,
        workspace_id: str,
        *,
        status: str | None = None,
        tags: list[str] | None = None,
        external_ref: str | None = None,
        name_prefix: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        deleted: bool = False,
        include_deleted: bool = False,
    ) -> dict:
        """One page, oldest first: ``{results, next_cursor}``. Every tag in ``tags`` must be on the file.

        ``deleted=True`` lists only soft deleted files that can still be restored (to find one to restore), ``include_deleted=True`` those plus the live files. A file past its retention is in neither."""
        params: list[tuple[str, str]] = [("tag", t) for t in tags or []]
        for key, value in (
            ("status", status),
            ("external_ref", external_ref),
            ("name_prefix", name_prefix),
            ("limit", limit),
            ("cursor", cursor),
        ):
            if value is not None:
                params.append((key, str(value)))
        for key, flag in (("deleted", deleted), ("include_deleted", include_deleted)):
            if flag:
                params.append((key, "true"))
        return self._c.request("GET", self._base(workspace_id), params=params)

    def iter(self, workspace_id: str, **filters: Any) -> Iterator[dict]:
        """Every matching file, following ``next_cursor``. ``filters`` are `list`'s."""
        cursor: str | None = filters.pop("cursor", None)
        while True:
            page = self.list(workspace_id, cursor=cursor, **filters)
            yield from page.get("results", [])
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def update(
        self,
        workspace_id: str,
        file_id: str,
        *,
        name: str | None = None,
        tags: list[str] | None = None,
        metadata: dict | None = None,
        if_version: int | None = None,
        index: bool | _Unset | None = UNSET,
        scope: dict | None = None,
    ) -> dict:
        """Change name, tags, metadata or scope. A field left out stays, an empty list or dict clears it.

        ``index`` is the file's own indexing setting: True or False beats its type's and the workspace's,
        None follows them, and leaving it out changes nothing. True on audio or video raises a 422
        (``indexing_unavailable``). It only sets the choice: use `index` to index a file that is already there.

        With ``if_version`` a file at another version raises `VersionConflict` (``.current`` is the stored file)."""
        body = {
            k: v
            for k, v in (
                ("name", name),
                ("tags", tags),
                ("metadata", metadata),
                ("scope", scope),
                ("if_version", if_version),
            )
            if v is not None
        }
        if not isinstance(index, _Unset):
            body["index"] = index
        return self._c.request("PATCH", self._one(workspace_id, file_id), json=body)

    def index(self, workspace_id: str, file_id: str) -> dict:
        """Index one file now, whatever the settings say, and turn its own setting on so a replacement is
        indexed too. Answers ``{result, file}``: ``queued``, or ``already_indexed``. Refused (402) with no credits.

        ``index_partial`` on a file is None when all of it was read, else ``{reason, unit, done, total}``."""
        return self._c.request("POST", f"{self._one(workspace_id, file_id)}/index")

    def forget_index(self, workspace_id: str, file_id: str) -> dict:
        """Remove one file's index and turn its own setting off, so the workspace and type settings do not
        index it again. Answers the file."""
        return self._c.request("DELETE", f"{self._one(workspace_id, file_id)}/index")

    def delete(self, workspace_id: str, file_id: str, *, if_version: int | None = None) -> dict:
        """Soft delete. Answers the deleted file."""
        params = {} if if_version is None else {"if_version": if_version}
        return self._c.request("DELETE", self._one(workspace_id, file_id), params=params)

    def restore(self, workspace_id: str, file_id: str) -> dict:
        """Bring a soft deleted file back. Answers the file. Free. A live file answers unchanged. Never brings back a
        version that was replaced.

        Raises a 409 error with code ``file_ref_taken`` when a live file holds its ``external_ref``."""
        return self._c.request("POST", f"{self._one(workspace_id, file_id)}/restore")

    def download_link(self, workspace_id: str, file_id: str, *, as_attachment: bool = False) -> dict:
        """A short lived link: ``{url, expires_in}``. Each link is metered. A browser opens it as a link, an image or a
        frame. A script in your web page cannot ``fetch`` it, nor PUT to an ``upload_url``: the storage allows only our
        own sites."""
        return self._c.request(
            "POST", f"{self._one(workspace_id, file_id)}/download-link", json={"as_attachment": as_attachment}
        )
