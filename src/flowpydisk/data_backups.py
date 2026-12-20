"""`data.backups`: bucket backups of deleted workspaces (``/data/v1/backups``, read only).

    data.workspaces.delete(ws["id"])                # its bucket is zipped within minutes
    for b in data.backups.list(ws["id"])["results"]:
        if b["status"] == "done":
            link = data.backups.download_link(ws["id"], b["id"])    # {url, expires_in}

A backup works for a deleted workspace too. The link opens without a key until ``expires_in`` seconds
have passed, so use it at once and do not store it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._paths import seg

if TYPE_CHECKING:
    from .data import Data


class DataBackups:
    def __init__(self, client: Data):
        self._c = client

    def list_all(self) -> dict:
        """Every backup the key reaches, deleted workspaces included: ``{results, count}``, each with its workspace's label."""
        return self._c.request("GET", "backups")

    def list(self, workspace_id: str) -> dict:
        """One workspace's backups, newest first: ``{results, count}``. Works after the workspace is deleted."""
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/backups")

    def get(self, workspace_id: str, backup_id: str) -> dict:
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/backups/{seg(backup_id)}")

    def download_link(self, workspace_id: str, backup_id: str) -> dict:
        """A short lived link to a ``done`` backup's zip: ``{url, expires_in}``. Free.

        Raises a 409 error with code ``backup_not_available`` while it is pending, failed or expired."""
        return self._c.request("POST", f"workspaces/{seg(workspace_id)}/backups/{seg(backup_id)}/download-link")
