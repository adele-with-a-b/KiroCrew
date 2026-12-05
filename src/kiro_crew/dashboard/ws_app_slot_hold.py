"""What an app's socket is told about the slot-list hold: ``slotsPartial`` and ``slotsHeldKeys``.

A restart serves slot lists before every slot is back (``state_parts/slot_list_hold.py``).
The dashboard's frames say so; an app's socket is told the same two facts, on the
connect snapshot (``ws._serve_ws``) and on every ``slots`` broadcast
(``websocket_hub._serialize_for_client``), so an app reads the restart label the
dashboard reads instead of waiting out its deadline after every connect.

Both fields are ALWAYS on an app's frame, ``false`` and ``[]`` included, unlike the
dashboard's, which leaves them out when unset (``slots_frame._slots_ws_envelope``):
an app's reader fails closed, so a frame without them means a Crew that does not say,
never "nothing is held".

The held keys pass :func:`ws_event_scope.filter_slots_for_app`, the gate the app's
rows pass, so an app is told only keys of chats it may see. A held key with no slot in
``state._slots`` (a tab the restore has not rebuilt yet) gives that gate nothing to
judge, so it is withheld: a bare key can name another app's chat or the person's.
shortcut: that is most held keys, and "not rebuilt yet" includes a dropped tab that
never comes back, held with no expiry; past the label's deadline an app then reads
``false`` and ``[]`` while such a chat is held. Upgrade by keeping the owner app and
origin beside a dropped key and judging it with ``app_sees_saved_chat``.
``slotsHoldChannels`` is not sent: it holds every channel session, most of which an
app's scope does not admit.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from kiro_crew.dashboard.ws_event_scope import filter_slots_for_app

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


def app_slot_hold_fields(
    held_keys: Iterable[str],
    *,
    partial: bool,
    app: str,
    allowed_events: frozenset[str],
    state: DashboardState,
) -> dict[str, object]:
    """``slotsPartial`` and the held keys *app* may see, for its ``slots`` frame.

    *held_keys* and *partial* are the hold the frame's rows were taken under;
    *allowed_events* is the scope set those rows were filtered with.
    """
    rows = [{"key": key} for key in held_keys if isinstance(key, str) and key]
    shown = filter_slots_for_app(rows, app, allowed_events, state)
    return {"slotsPartial": bool(partial), "slotsHeldKeys": [row["key"] for row in shown]}
