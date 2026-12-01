"""The words a session tool adds for a working session that waits on the model.

``session_read_message`` and ``session_status`` say a running session is "still
working". When the reply also carries ``model_wait_s``, the gateway's reading of the
target's own prompt loop (``kiro_crew.dashboard.slot_model_wait``), the turn has been
silent that long with no tool call and no ask open, and the line says so: a reader can
then tell a slow model from a dead chat. No field adds nothing.
"""

from __future__ import annotations

from typing import Any


def words(resp: dict[str, Any]) -> str:
    """``, waiting on the model for 4m`` from a reply's ``model_wait_s``, else ``""``."""
    secs = resp.get("model_wait_s")
    if not isinstance(secs, int) or isinstance(secs, bool) or secs < 0:
        return ""
    hours, rest = divmod(secs, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        age = f"{hours}h {minutes}m"
    elif minutes:
        age = f"{minutes}m"
    else:
        age = f"{seconds}s"
    return f", waiting on the model for {age}"
