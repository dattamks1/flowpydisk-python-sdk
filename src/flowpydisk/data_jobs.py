"""`data.jobs`: long work of a workspace (``/data/v1/workspaces/{id}/jobs``), looked up by id.

job = data.jobs.wait(ws["id"], job["id"])      # until it has ended
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from ._errors import FlowpyDiskError
from ._paths import seg

if TYPE_CHECKING:
    from .data import Data

#: States a job never leaves.
ENDED = frozenset({"done", "needs_credits", "failed"})


class DataJobs:
    def __init__(self, client: Data):
        self._c = client

    def list(self, workspace_id: str, *, limit: int | None = None, cursor: str | None = None) -> dict:
        """One page, newest first: ``{results, next_cursor, has_more}``."""
        params = {k: v for k, v in (("limit", limit), ("cursor", cursor)) if v is not None}
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/jobs", params=params)

    def get(self, workspace_id: str, job_id: str) -> dict:
        """``{id, kind, state, total, done, result, error, created_at, finished_at}``."""
        return self._c.request("GET", f"workspaces/{seg(workspace_id)}/jobs/{seg(job_id)}")

    def wait(self, workspace_id: str, job_id: str, *, timeout: float = 600.0, interval: float = 2.0) -> dict:
        """Poll `get` until the job has ended and return it, whatever its ``state``: ``done``, ``needs_credits`` or
        ``failed``. Raises `FlowpyDiskError` with ``code`` ``job_not_finished`` and the job as ``detail`` once
        ``timeout`` seconds have passed."""
        if interval <= 0:
            raise ValueError("interval must be more than 0 seconds.")
        deadline = time.monotonic() + timeout
        while True:
            job = self.get(workspace_id, job_id)
            if job["state"] in ENDED:
                return job
            left = deadline - time.monotonic()
            if left <= 0:
                raise FlowpyDiskError(
                    f"Job {job_id} was not finished within {timeout:g} s (state {job['state']}).",
                    code="job_not_finished",
                    detail=job,
                )
            time.sleep(min(interval, left))
