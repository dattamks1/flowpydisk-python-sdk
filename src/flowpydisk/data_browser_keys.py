"""`data.browser_keys`: short lived, read only keys for the visitors of your web page
(``/data/v1/workspaces/{id}/browser-keys``).

    made = data.browser_keys.create(ws["id"], ["https://app.example.com"],
                                    scope={"boundary": ["account:42"], "visible_to": ["user:7"]})
    send_to_the_page(made["key"], made["expires_at"])
    data.browser_keys.delete(ws["id"], made["id"])            # at the sign-out

Call this on your server, for a visitor you have checked. The page then calls the API with ``fetch``: it can search and
read files and records as that one reader, and nothing else. Never put your own API key in a page. Until the platform
turns browser keys on every call raises ``not_found``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._paths import seg

if TYPE_CHECKING:
    from .data import Data


class DataBrowserKeys:
    def __init__(self, client: Data):
        self._c = client

    @staticmethod
    def _base(workspace_id: str) -> str:
        return f"workspaces/{seg(workspace_id)}/browser-keys"

    def create(
        self,
        workspace_id: str,
        origins: list[str],
        *,
        scope: dict | None = None,
        whole_workspace: bool | None = None,
        expires_in: int | None = None,
    ) -> dict:
        """Make one: ``{id, key, workspace_id, origins, scope, whole_workspace, expires_at}``. ``key`` is shown this once.

        ``origins`` are the web origins it works from, 1 to 10, each like ``https://app.example.com``. In a workspace that
        requires scopes ``scope`` names the one reader, ``{"boundary": ["account:42"], "visible_to": ["user:7"]}``. In one
        that does not, pass ``whole_workspace=True``: everybody with the key then reads all of it. ``expires_in`` is 60 to
        3600 seconds, 900 when left out, and never longer than your API key lives.

        The origin stops other websites, not a script with a stolen key. So keep it short, and make browser keys with an API
        key of their own that has a daily credit limit: what they cost counts for that key.

        One API key may have 10,000 live. One more raises ``Throttled`` with the code ``browser_key_limit``."""
        body: dict[str, Any] = {"origins": origins}
        given = (("scope", scope), ("whole_workspace", whole_workspace), ("expires_in", expires_in))
        body |= {k: v for k, v in given if v is not None}
        return self._c.request("POST", self._base(workspace_id), json=body)

    def delete(self, workspace_id: str, browser_key_id: str) -> None:
        """End it now, for a sign-out. Only the API key that made it can. A download link it was already given lives on
        until its own ``expires_in`` has passed."""
        self._c.request("DELETE", f"{self._base(workspace_id)}/{seg(browser_key_id)}")
