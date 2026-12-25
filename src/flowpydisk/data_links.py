"""`data.links`: links between the things of a workspace (``/data/v1/workspaces/{id}/links``).

    order = {"collection": "orders", "external_id": "o-1"}
    data.links.create(ws["id"], order, {"file_id": f["id"]}, "invoiced_by")
    data.links.follow(ws["id"], order, steps=2)["items"]

An end is ``{"file_id": ...}``, ``{"collection": ..., "external_id": ...}`` or ``{"memory_id": ...}``. Every call needs
the ``graph`` capability.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ._paths import seg

if TYPE_CHECKING:
    from .data import Data


def _moment(value: str | datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else value


class DataLinks:
    def __init__(self, client: Data):
        self._c = client

    @staticmethod
    def _base(workspace_id: str) -> str:
        return f"workspaces/{seg(workspace_id)}/links"

    def create(
        self,
        workspace_id: str,
        start: dict,
        end: dict,
        type: str,
        *,
        source: str | None = None,
        properties: dict | None = None,
        starts_at: str | datetime | None = None,
        ends_at: str | datetime | None = None,
        version: int | None = None,
        scope: dict | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Write one link from ``start`` to ``end``. The same ends, ``type`` and ``source`` are the same link, and
        writing it again replaces its properties and dates. A lower ``version`` than the stored one changes nothing
        (``applied`` False). A record that does not exist yet may be named: the link waits for it.
        ``scope`` narrows who may read the link: ``boundary``, ``visible_to``, either or neither. Without one it is
        read by whoever reads both ends."""
        body: dict[str, Any] = {"from": start, "to": end, "type": type}
        for key, value in (
            ("source", source),
            ("properties", properties),
            ("starts_at", _moment(starts_at)),
            ("ends_at", _moment(ends_at)),
            ("version", version),
            ("scope", scope),
        ):
            if value is not None:
                body[key] = value
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        return self._c.request("POST", self._base(workspace_id), json=body, headers=headers)

    def batch(self, workspace_id: str, links: list[dict], *, idempotency_key: str | None = None) -> dict:
        """Write many links, each on its own: ``{results: [...]}``, one per link. Each is the body of the API's
        ``POST links``: ``{"from": ..., "to": ..., "type": ...}`` and what `create` takes."""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        return self._c.request("POST", f"{self._base(workspace_id)}/batch", json={"links": links}, headers=headers)

    def list(
        self,
        workspace_id: str,
        item: dict | None = None,
        *,
        direction: str | None = None,
        types: list[str] | None = None,
        sources: list[str] | None = None,
        at: str | datetime | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict:
        """One page of the links of ``item`` (an end), or of the workspace: ``{results, next_cursor, has_more}``.

        ``direction`` is ``out``, ``in`` or ``both`` (default). ``at`` keeps links true at that time."""
        params = [(k, str(v)) for k, v in (item or {}).items()]
        params += [("type", t) for t in types or []] + [("source", s) for s in sources or []]
        for key, value in (("direction", direction), ("at", _moment(at)), ("limit", limit), ("cursor", cursor)):
            if value is not None:
                params.append((key, str(value)))
        return self._c.request("GET", self._base(workspace_id), params=params)

    def iter(self, workspace_id: str, item: dict | None = None, **filters: Any) -> Iterator[dict]:
        """Every matching link, following ``next_cursor``. ``filters`` are `list`'s."""
        cursor: str | None = filters.pop("cursor", None)
        while True:
            page = self.list(workspace_id, item, cursor=cursor, **filters)
            yield from page.get("results", [])
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def follow(
        self,
        workspace_id: str,
        start: dict,
        *,
        types: list[str] | None = None,
        sources: list[str] | None = None,
        direction: str | None = None,
        at: str | datetime | None = None,
        steps: int | None = None,
        limit: int | None = None,
    ) -> dict:
        """What ``start`` is linked to, up to ``steps`` (1 to 3) away: ``{items, links, truncated}``, each item once
        with the ``steps`` it took and the link it was reached ``via``."""
        body: dict[str, Any] = {"from": start}
        for key, value in (
            ("types", types),
            ("sources", sources),
            ("direction", direction),
            ("at", _moment(at)),
            ("steps", steps),
            ("limit", limit),
        ):
            if value is not None:
                body[key] = value
        return self._c.request("POST", f"{self._base(workspace_id)}/follow", json=body)

    def get(self, workspace_id: str, link_id: str) -> dict:
        return self._c.request("GET", f"{self._base(workspace_id)}/{seg(link_id)}")

    def delete(self, workspace_id: str, link_id: str) -> None:
        """Delete a link for good. One the platform made raises a 409 with code ``system_link``."""
        return self._c.request("DELETE", f"{self._base(workspace_id)}/{seg(link_id)}")
