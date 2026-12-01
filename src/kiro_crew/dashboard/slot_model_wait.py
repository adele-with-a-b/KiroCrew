"""A chat slot's "waiting on the model" fact, read from the client its turn runs on.

The client's prompt loop owns the answer (:mod:`kiro_crew.acp.model_wait`): its own
silence clock, with no tool call and no ask open, past the ``slow_model_gap`` bar.
This module computes nothing. :func:`model_wait_secs_of` reads that answer for a
running slot, for the slot list the dashboard draws its working indicator from and
for the session-control routes a conductor's ``session_read_message`` and
``session_status`` read. :func:`watch_model_wait` points the client's watcher at the
slot-list push, so a browser learns the moment the answer changes instead of
polling for it.

A client that keeps no such clock answers nothing, and the slot reads as before.
"""

from __future__ import annotations

import time
from typing import Any


def _model_wait(slot: Any) -> float | None:
    if not getattr(slot, "running", False):
        return None
    read = getattr(getattr(slot, "_acp_client", None), "model_wait_secs", None)
    if not callable(read):
        return None
    try:
        secs = read()
    except Exception:
        return None
    if isinstance(secs, bool) or not isinstance(secs, (int, float)):
        return None
    return float(secs)


def model_wait_secs_of(slot: Any) -> int | None:
    """Whole seconds the running turn has waited on the model, or None."""
    secs = _model_wait(slot)
    return None if secs is None else int(secs)


def model_wait_field(slot: Any) -> dict[str, int]:
    """``{"model_wait_s": n}`` for a session-control reply, or nothing when not waiting."""
    secs = model_wait_secs_of(slot)
    return {} if secs is None else {"model_wait_s": secs}


def model_wait_since_ms(slot: Any) -> int | None:
    """When that wait began, in epoch milliseconds, for a reader that ticks it live.

    Rounded to the second, so every push of the same wait carries the same value.
    """
    secs = _model_wait(slot)
    if secs is None:
        return None
    return round(time.time() - secs) * 1000


def watch_model_wait(state: Any, client: Any) -> None:
    """Push the slot list whenever *client*'s turn starts or stops waiting on the model."""
    if client is not None and hasattr(client, "on_model_wait_change"):
        client.on_model_wait_change = state.push_slots_update
