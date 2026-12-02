"""The "Not now" control: the owner sets one reply ask aside until the agent asks again.

A chat whose newest finished reply asks the owner something (an ``[OPTIONS:]``
line or a line opening with a question label, the ``options`` and ``labelled``
kinds of ``needs_you``) lights the owner's Needs you list. Pressing "Not now"
under that reply names the reply's row (``meta.mid``); while the newest reply
ask is still that row, the projection leaves it out of ``needs_you``, so every
reader of the field (the sidebar entry, the counts, the badges) follows with no
change of its own. A newer reply that asks again is another row, so it lights
the chat again; the same reply never does.

Every row carries :data:`FIELD`: ``None`` when the newest reply asks the owner
nothing (or asks someone else), else ``{row_id, first_words, set_aside}`` for
that ask, which is where the chat draws the control and the sidebar its calm
line. Approvals and question cards block the agent, so they are never here and
can never be set aside.

Where an installed app's store of waiting asks knows the chat
(``dashboard/waiting_asks_store.py``), its labelled questions are the store's
records and the app keeps their mark. The row then carries ``shown_through``
too, the control sits under the newest finished reply and names the question,
and the same route passes the press on to the app's quiet route
(``dashboard/waiting_asks_quiet.py``) before it sets the chat's own mark. The
chat's own mark also hides the store's questions asked at or before the reply
it names (``needs_you.store_view``), so the two never disagree for long.

The mark is one string on the slot (:data:`ATTR`), saved on the metadata line
(:data:`META_KEY`) so a reload and a restart keep it. Only the dashboard user
sets it, through :func:`api_chat_slot_set_aside` (the mute toggles' user-only
fences); no agent route or MCP tool reaches it. Nothing is sent to the agent and
no transcript row is written.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import waiting_asks_quiet, waiting_asks_store
from kiro_crew.dashboard.needs_you import (
    Ask,
    StoreView,
    clean_words,
    newest_reply_row,
    store_line_words,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The row field.
FIELD = "reply_ask"
#: The slot attribute holding the set-aside reply's ``meta.mid``, ``""`` for none.
ATTR = "_needs_you_set_aside"
#: Its key on the metadata line.
META_KEY = "needs_you_set_aside"
#: The longest row id the route accepts; a ``meta.mid`` is far shorter.
ROW_ID_MAX = 200

_OPERATION = "chat.slot_set_aside"


def split_set_aside(
    slot: Any,
    asks: list[Ask],
    store: StoreView | None = None,
    *,
    rows: Sequence[Mapping[str, Any]] = (),
    newest_reply_ts: str = "",
    turn_running: bool = False,
    redact: Callable[[str], str] | None = None,
) -> tuple[list[Ask], dict[str, Any] | None]:
    """The reply *asks* that still count, and the row's :data:`FIELD` value.

    *asks* are ``needs_you.reply_asks``' answer: none, or the newest reply's one
    ask. An ask with no row cannot be named, so it is never set aside.

    *store* is the chat's questions in an installed app's store
    (``needs_you.store_view``), when one knows the chat. While it holds a question
    that lights the chat or one a "Not now" hides, the row carries a value for
    them too, with ``shown_through``: the newest asking time among them, which
    the press sends back so a question the page never drew is not set aside. Its
    ``row_id`` is the reply ask's row when there is one, else the newest finished
    reply (*newest_reply_ts* among *rows*), which is where the person looks; its
    ``first_words`` name the question. None is offered while a turn runs: the
    turn's own question may not be in the store yet.
    """
    kept, value = asks, None
    if asks and asks[0].row_id:
        ask = asks[0]
        aside = getattr(slot, ATTR, "") == ask.row_id
        value = {"row_id": ask.row_id, "first_words": ask.words, "set_aside": aside}
        kept = [] if aside else asks
    if store is None or turn_running or not (store.lit or store.quieted):
        return kept, value
    row_id = value["row_id"] if value else newest_reply_row(rows, newest_reply_ts)
    if not row_id:
        return kept, value
    asked = [row.asked_at for row in (*store.lit, *store.quieted) if row.asked_at is not None]
    if value is not None:
        words = value["first_words"]
    else:
        oldest = (store.lit or store.quieted)[0]
        words = clean_words(store_line_words(oldest), redact) if redact is not None else ""
    return kept, {
        "row_id": row_id,
        "first_words": words,
        "set_aside": not store.lit and (value is None or value["set_aside"]),
        "shown_through": max(asked, default=0.0),
    }


def _refuse(code: str, message: str, status: int) -> web.Response:
    return web.json_response({"ok": False, "error": message, "code": code}, status=status)


_NOT_WAITING = (
    "not_waiting",
    "Nothing was set aside: this ask changed or was answered since it was shown.",
    409,
)
_STORE_UNAVAILABLE = (
    "ask_store_unavailable",
    "Nothing changed: the app that keeps these questions is not running.",
    503,
)


async def _tell_the_app(
    request: web.Request, slot: Any, quiet: bool, drawn: Any, shown_through: float
) -> tuple[str, str, int] | None:
    """Pass the press on store questions to the app that keeps them; ``None`` once it took it.

    *drawn* is the ``shown_through`` the page sent, *shown_through* the one the
    row carries now. A page that drew none, or an older one than the row now
    shows, would set aside a question the person never saw: ``not_waiting``, as
    for a reply ask that changed. The app refuses the same way for a question it
    holds and the gateway has not read yet. An app that does not answer, or
    answers anything else, changes nothing: ``ask_store_unavailable``.
    """
    if isinstance(drawn, bool) or not isinstance(drawn, (int, float)) or not math.isfinite(drawn):
        return _NOT_WAITING
    if quiet and drawn < shown_through:
        return _NOT_WAITING
    snapshot = waiting_asks_store.current()
    if not snapshot.app:
        return _STORE_UNAVAILABLE
    # Deferred: chat_utils imports the state facade, which imports the projection.
    from kiro_crew.dashboard.chat_utils import effective_session_key

    try:
        await asyncio.to_thread(
            waiting_asks_quiet.post_quiet,
            snapshot.app,
            snapshot.quiet_route,
            key=effective_session_key(slot),
            quiet=quiet,
            shown_through=float(drawn),
        )
    except waiting_asks_quiet.QuietRefused:
        return _NOT_WAITING
    except waiting_asks_quiet.QuietNoEcho:
        # A route that ignores ``shown_through`` may have hidden a question the
        # person never saw: that app's store is not counted from here on, and
        # every chat is drawn again by the newest-reply rule.
        waiting_asks_store.distrust(snapshot.declared)
        request.app["state"].push_slots_update()
        return _STORE_UNAVAILABLE
    except waiting_asks_quiet.QuietUnavailable as exc:
        logger.warning("set-aside: the waiting asks app did not take the press (%s)", exc)
        return _STORE_UNAVAILABLE
    runner = waiting_asks_store.runner_of(request.app)
    if runner is not None:
        runner.poke()
    return None


async def api_chat_slot_set_aside(request: web.Request) -> web.Response:
    """PATCH /api/chat/slots/{slot}/set-aside -- "Not now", or "Bring back".

    Body ``{"row_id": str, "set_aside": bool}``. Setting aside lands only while
    *row_id* is still the chat's open reply ask, judged under the slot metadata
    lock; otherwise ``409 not_waiting`` (as the Board's Skip refuses a stale
    press), so an ask that arrived after the page drew is never hidden unseen.
    Bringing back clears the mark when it names that row. Persisted before the
    answer; every open window gets the new row from the slots frame.

    When the row's ask carries ``shown_through`` (store questions), the body
    must carry the ``shown_through`` the page drew, and the app that keeps the
    questions is told before anything is marked here: ``409 not_waiting`` when
    a question newer than the page drew waits, ``503 ask_store_unavailable``
    when the app does not take it, and then nothing has changed.
    """
    # Deferred: chat_folders imports the state facade, which imports the projection.
    from kiro_crew.dashboard import chat_folders
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    owned = chat_folders.user_owned_slot(request, _OPERATION, "set_aside")
    if isinstance(owned, web.Response):
        return owned
    state, slot, request_app, authorized_history_key = owned
    name = request.match_info["slot"]
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    row_id = body.get("row_id")
    wanted = body.get("set_aside")
    if not isinstance(row_id, str) or not row_id or len(row_id) > ROW_ID_MAX:
        return _refuse("row_id_invalid", "row_id must name the reply", 400)
    if not isinstance(wanted, bool):
        return _refuse("set_aside_not_bool", "set_aside must be a boolean", 400)
    source, caller = chat_folders._audit_origin(request)

    def audit(outcome: str, error: str = "") -> None:
        sel().log_api_access(
            caller=caller,
            operation=_OPERATION,
            outcome=outcome,
            source=source,
            resources=name,
            error=error,
        )

    # Store questions: the app keeps their mark, so it is told first, and off the
    # slot-metadata lock (one lock for every slot, and the app may take its whole
    # deadline to answer). The slot is judged again under the lock below.
    shown = slot.to_dict().get(FIELD)
    told_app = (
        isinstance(shown, dict) and shown.get("row_id") == row_id and "shown_through" in shown
    )
    if told_app:
        refusal = await _tell_the_app(
            request, slot, wanted, body.get("shown_through"), shown["shown_through"]
        )
        if refusal is not None:
            audit("denied", refusal[1])
            return _refuse(*refusal)

    async with chat_folders._slot_meta_txn_lock(state):
        if (
            state._slots.get(name) is not slot
            or slot_history_key(slot) != authorized_history_key
            or not chat_folders.app_owns_transcript(
                state._slots, request_app, authorized_history_key
            )
        ):
            audit("denied", "session was deleted or rebound")
            return _refuse("session_gone", "session was deleted or rebound", 409)
        prior = getattr(slot, ATTR, "")
        if wanted:
            shown = slot.to_dict().get(FIELD)
            if not isinstance(shown, dict) or shown.get("row_id") != row_id:
                audit("denied", "not the open reply ask")
                return _refuse(
                    "not_waiting",
                    "Nothing was set aside: this ask changed or was answered since it was shown.",
                    409,
                )
            new = row_id
        else:
            # Brought back through the app: an older mark of the chat's own would
            # keep hiding the store's questions, so it goes too.
            new = "" if prior == row_id or told_app else prior
        if new == prior:
            audit("allowed")
            return web.json_response({"ok": True, "set_aside": wanted, "changed": False})
        # shortcut: the live mark is set before the save rather than staged
        # through the save's folds as the mute toggles do, so a slots frame sent
        # during the save can show it early; a failed save puts it back and
        # sends the row again. Stage it like ``muted_override`` if that window
        # ever matters.
        setattr(slot, ATTR, new)
        committed = False

        def _committed() -> None:
            nonlocal committed
            committed = True

        try:
            saved = await save_slot_off_loop(
                state,
                slot,
                force=True,
                best_effort=False,
                expected_history_key=authorized_history_key,
                after_commit_under_lock=_committed,
            )
        except Exception:
            setattr(slot, ATTR, prior)
            slot._dirty = True
            state.push_slots_update()
            audit("denied", "could not persist")
            logger.warning("set-aside of slot=%s not saved", slot.key, exc_info=True)
            return _refuse("set_aside_save_failed", "could not save; please retry", 503)
        if not saved or not committed:
            setattr(slot, ATTR, prior)
            state.push_slots_update()
            audit("denied", "session has no durable record")
            return _refuse("session_gone", "this session cannot be saved yet", 409)
    state.push_slots_update()
    audit("allowed")
    return web.json_response({"ok": True, "set_aside": wanted, "changed": True})
