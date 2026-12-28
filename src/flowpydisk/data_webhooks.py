"""`data.webhooks`: the webhooks of a workspace and what was sent (``/data/v1/workspaces/{id}/webhooks``), to read.

for d in data.webhooks.deliveries(ws["id"], hook["id"], status="failed")["results"]:
    print(d["event"], d["response_status"], d["error"])

An owner or an admin makes and changes a webhook, signed in to the Data console: no key can. Reading needs a
``read_write`` key and the ``webhooks`` capability. Until the platform turns webhooks on every call raises
``not_found``. A receiver checks what it gets with `flowpydisk.verify_webhook`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from ._paths import seg

if TYPE_CHECKING:
    from .data import Data


class DataWebhooks:
    def __init__(self, client: Data):
        self._c = client

    def list(self, workspace_id: str) -> dict:
        """``{results, limit}``, oldest first. ``url`` comes without its query, and never with the secret."""
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/webhooks")

    def get(self, workspace_id: str, webhook_id: str) -> dict:
        """One webhook, with its ``status`` and, when it is paused, its ``pause_reason``."""
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/webhooks/{seg(webhook_id)}")

    def deliveries(
        self,
        workspace_id: str,
        webhook_id: str,
        *,
        status: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict:
        """One page of what was sent in the last 30 days, newest first: ``{results, next_cursor, has_more}``. ``status``
        is ``pending``, ``sending``, ``succeeded``, ``retrying``, ``failed``, ``expired`` or ``withheld``."""
        given = (("status", status), ("limit", limit), ("cursor", cursor))
        params = {k: v for k, v in given if v is not None}
        path = f"workspaces/{seg(workspace_id)}/webhooks/{seg(webhook_id)}/deliveries"
        return self._c.request("GET", path, params=params)

    def iter_deliveries(self, workspace_id: str, webhook_id: str, **filters: Any) -> Iterator[dict]:
        """Everything sent in the last 30 days, following ``next_cursor``. ``filters`` are those of `deliveries`."""
        cursor: str | None = filters.pop("cursor", None)
        while True:
            page = self.deliveries(workspace_id, webhook_id, cursor=cursor, **filters)
            yield from page.get("results", [])
            cursor = page.get("next_cursor")
            if not cursor:
                return
