"""The ``history_deleted`` frame: a chat's history was deleted for good.

A close and a delete both drop a chat from the slot list, so an app that keeps
records by chat needs this frame to tell them apart. The post-delete teardown sends
it once per chat a delete removed: ``{"key", "session_key", "at", "session_live"}``,
the history key the delete took, the ``KIROCREW_SESSION_KEY`` of that chat's processes,
the epoch seconds of the unlink, and whether that session key is still in use: another
live slot still runs on it (two slots can share one, ``transcript_binding``) or a kept
closed row still holds it. The slot rule
(``ws_event_scope._slot_visible``) decides who hears it, judging a :class:`DeletedChat`
that rides beside the payload for the gate alone. WebSocket only: the SSE stream writes an unknown note as a ``notification``.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

HISTORY_DELETED_EVENT = "history_deleted"
#: Where the gate finds the :class:`DeletedChat` in the data it is handed.
_GATE_KEY = "_deleted_chat"


@dataclass(frozen=True)
class DeletedChat:
    """One deleted chat, as the delete read it before the unlink.

    ``_app`` and ``_origin`` have a slot's own attribute names, so the slot rule
    reads this record exactly as it reads a live slot.
    """

    key: str
    session_key: str
    _app: str
    _origin: str
    at: float
    #: Whether *session_key* still resolves to a transcript after the unlink: a kept
    #: closed row Crew can bring back on the same key.
    kept_row: bool = False


def _now() -> float:
    """The one clock the frame reads, once per delete."""
    return time.time()


def deleted_chat(
    key: str, session_key: str, app: str, origin: str, *, kept_row: bool = False
) -> DeletedChat:
    """The record of a chat whose transcript was just unlinked, stamped now."""
    return DeletedChat(key, session_key, app, origin, _now(), kept_row)


def deleted_chat_of(data: object) -> DeletedChat | None:
    """The record a ``history_deleted`` frame was sent with, or None."""
    chat = data.get(_GATE_KEY) if isinstance(data, dict) else None
    return chat if isinstance(chat, DeletedChat) else None


def send_history_deleted(state: Any, chat: DeletedChat) -> None:
    """Hand the frame for *chat* to every socket the scope gate admits.

    Sent once the deleted row's own slot is out of the registry. ``session_live`` is
    true when a kept closed row still holds the session key (``kept_row``) or the
    teardown's keep test says another live slot still runs on it.
    """
    # Call-time, as the teardown imports it.
    from kiro_crew.dashboard.session_owners import slot_owns_session

    payload = {
        "key": chat.key,
        "session_key": chat.session_key,
        "at": chat.at,
        "session_live": chat.kept_row or slot_owns_session(state, chat.session_key, chat.key),
    }
    message = json.dumps({"type": HISTORY_DELETED_EVENT, "data": payload})
    state._send_ws_all(HISTORY_DELETED_EVENT, {**payload, _GATE_KEY: chat}, message)
