"""Answer the history layer's question: which origin does the chat on this key have.

The history layer creates a first line for a chat still in memory when the
chat's file was lost (``kiro_crew/history_live_origin.py``). This module gives
it the answer from the dashboard's live slots: the origin of the chats whose
transcript is that key. A slot with no origin (a channel chat, a workflow tab)
adds nothing. Two live chats of different origins on one transcript are not
decided here, and the line then gets none.

The state is held by a weak reference, so a state that is gone answers ``""``.
"""

from __future__ import annotations

import weakref
from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.history_live_origin import install_live_origin_lookup

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


def install_for(state: DashboardState) -> None:
    """Make *state*'s live slots the answer to the history layer's origin lookup."""
    ref = weakref.ref(state)

    def _origin_of(key: str) -> str:
        live = ref()
        if live is None:
            return ""
        # A snapshot of the values: the lookup runs on writer threads while the
        # loop adds and removes slots.
        origins = {
            slot._origin
            for slot in list(live._slots.values())
            if slot._origin and slot_history_key(slot) == key
        }
        return origins.pop() if len(origins) == 1 else ""

    install_live_origin_lookup(_origin_of)
