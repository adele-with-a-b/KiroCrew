"""Whether a running turn is waiting on the model, read live from the prompt loop's clock.

The client's prompt loop (``client_turn._prompt_loop``) keeps the clock, and
nothing else computes the answer:

- it stamps ``_model_wait_from`` when it goes back to reading with every frame
  handled (:func:`silence_starts`), so a turn, an agent-started turn or a turn
  adopted after a gateway restart counts from the loop's own start;
- a frame clears it (:func:`note_frame`), and so does the end of the turn;
- a frame being handled is not silence, and that includes an approval or a
  question waiting on the person: the loop is parked at its yield then;
- an open tool call (``_tool_dispatched``) is not the model's wait either.

What is left is silence the model holds. Folded with ``_last_activity`` like the
stale cutoff's own clock, and past :data:`MODEL_GAP_SLOW_SECS` (the bar the
turn-anomaly line's ``slow_model_gap`` holds a finished turn to), the turn is
waiting on the model. :func:`note_read` tells the client's
``on_model_wait_change`` watcher when that turns true, and :func:`note_frame`
when it turns false again, so a reader is pushed the change instead of polling.

This only tells. No cutoff reads it and nothing ends a turn on it.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from kiro_crew.tracing.turn_anomalies import MODEL_GAP_SLOW_SECS

logger = logging.getLogger(__name__)


def silence_starts(client: Any, now: float) -> None:
    """The loop is about to read with nothing in hand: the silence runs from *now*."""
    if client._model_wait_from is None:
        client._model_wait_from = now


def model_wait_secs(client: Any, now: float | None = None) -> float | None:
    """Seconds the model has held the turn silent, once past the bar; else None."""
    since = client._model_wait_from
    if since is None or client._tool_dispatched:
        return None
    at = time.monotonic() if now is None else now
    silent = at - max(since, client._last_activity)
    return silent if silent > MODEL_GAP_SLOW_SECS else None


def note_read(client: Any, now: float) -> None:
    """After a read that brought nothing: tell the watcher when the answer changed."""
    shown = model_wait_secs(client, now) is not None
    if shown != client._model_wait_shown:
        client._model_wait_shown = shown
        _tell(client)


def note_frame(client: Any) -> None:
    """A frame arrived, or the turn ended: the silence is over."""
    client._model_wait_from = None
    if client._model_wait_shown:
        client._model_wait_shown = False
        _tell(client)


def _tell(client: Any) -> None:
    hook = getattr(client, "on_model_wait_change", None)
    if hook is None:
        return
    try:
        hook()
    except Exception:
        # Best-effort: a watcher that fails must never touch the turn it watches.
        logger.debug("model-wait watcher failed", exc_info=True)
