"""``GET /api/chat/session-ids``: every chat a caller may see, open or closed, by its native ids.

An app that keeps records by native session id needs, for a chat it never saw
live, the chat's key, its ids, its provider and its agent's name: facts the
session map holds and no other route gives for a closed chat. This route answers
those and nothing else. It never returns a title, a word of a chat, a path, a
channel binding, a privacy flag or the key of the chat that opened another.

**Who may call it.** Any caller whose request carries an app claim is that app,
whatever carried the claim: an app token, or an internal-secret call the token
middleware derived an app for (an app's agent). It is served only through its own
exact ``permissions.api`` entry, ``=/api/chat/session-ids``, in the list the owner
approved. A wider entry the token middleware also admits (``/api/chat``,
``/api/*``, ``*``) is refused here with the uniform 404, so an app that holds the
slot routes gains no closed chat without a new approval. An app sees the chats its
approved slot scope shows it: a live chat by the slot list's rule
(``ws_event_scope.app_sees_slot``, plus the foreign-binding refusal of the sids
route), a closed one by the same rule on its saved owner app and origin
(``ws_event_scope.app_sees_saved_chat``). A dashboard session (an empty app claim)
must be the owner's: the slot checkpoint refuses any other with ``403 owner_only``
(``slot_ownership.PERSON_CHECKPOINT_ROUTES``). The owner, and an internal caller
with no app claim at all, get every chat that passes the other checks.

**Which chats.** Each map row gets one verdict; a row that cannot be judged is
left out:

1. its stored key is canonical (``SessionMap.sid_rows``);
2. open: every live slot on the key can be judged; closed: the key is a
   ``dashboard:`` key whose transcript exists, links to no other conversation
   and has a readable metadata line;
3. its memory mode is a known one (a mode no reader knows is left out);
4. it is not a live Conductor-mode worker. A chat another chat opened
   (``created_by`` on its slot or its line) is listed with ``dispatched: true``
   while :data:`LIST_DISPATCHED` is on and left out while it is off;
5. the caller's scope.

A row that passes all five is listed, unless it is private: a privacy flag on the
row, or an incognito or temporary mode on a live slot or on the line. A private
chat is never listed. It is named only through an id the caller sent: such an id
goes back in ``private_sids``, and nothing else about the chat does.

The saved line is a file the agent's own tools can write, so a rewritten ``app``
or ``origin`` can widen what an app is shown, as it can for the ``history_deleted``
frame and the app filter of ``/api/sessions``; this route's decision record under
``docs/decisions/`` (``apps-read-session-ids-through-the-gateway``) accepts that.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers.sessions_parts.app_scope import (
    _app_not_found,
    _audit_app_allow,
    _audit_app_decision,
)
from kiro_crew.validation import bounded_session_id

logger = logging.getLogger(__name__)

#: The route's path, and the exact ``permissions.api`` entry an app holds for it.
ROUTE = "/api/chat/session-ids"

#: Whether a chat another chat opened is listed with ``dispatched: true``. Off, such a
#: chat is left out and a row has no ``dispatched`` key. A live Conductor-mode worker,
#: an incognito chat and a temporary chat are never listed either way.
LIST_DISPATCHED = True

#: The most ``sid`` values one call may send; more is ``400 too_many_sids``.
MAX_SIDS = 100

#: The operation name every audit row of this route carries.
_OPERATION = "session_ids"

#: The one key prefix a closed chat can be judged under: a dashboard chat whose
#: transcript is its own. A channel or cron row's ownership is not on its line.
_DASHBOARD_PREFIX = "dashboard:"

#: The longest agent name and creation stamp an answer carries; longer reads null.
_AGENT_MAX = 128
_CREATED_AT_MAX = 64

#: :func:`_mode_verdict`'s answers.
_OPEN, _PRIVATE = "open", "private"


def _short_text(value: object, limit: int) -> str | None:
    """*value* when it is a non-empty string of at most *limit* characters, else None."""
    return value if isinstance(value, str) and value and len(value) <= limit else None


def _mode_verdict(mode: object) -> str | None:
    """``"open"``, ``"private"`` (incognito or temporary), or None for a mode no reader knows.

    Absent reads as persistent. Fail closed otherwise: a value that is not a string,
    or a string no reader knows, cannot be judged, as the restricted-session gate
    refuses it.
    """
    from kiro_crew.execution_context import MEMORY_MODES
    from kiro_crew.history_derivation import INCOGNITO_MEMORY_MODES

    if mode is None:
        return _OPEN
    if not isinstance(mode, str):
        return None
    normalized = mode.strip().lower()
    if normalized not in MEMORY_MODES:
        return None
    return _PRIVATE if normalized in INCOGNITO_MEMORY_MODES else _OPEN


def _line_text(meta: dict[str, Any], field: str) -> str | None:
    """The line's *field* as text: ``""`` when absent or null, None for any other non-string.

    Fail closed: a ``false``, ``0`` or ``[]`` is not read as an empty value.
    """
    value = meta.get(field)
    if value is None:
        return ""
    return value if isinstance(value, str) else None


def _saved_facts(log: Any, key: str) -> dict[str, Any] | None:
    """What a closed chat's metadata line says, or None when it cannot be judged.

    Blocking file IO; run it off the event loop.
    """
    if not key.startswith(_DASHBOARD_PREFIX):
        return None
    try:
        if not log.has_log(key):
            return None
        meta, readable = log.get_metadata_status(key)
    except Exception:
        logger.debug("session ids: metadata of %s unreadable", key, exc_info=True)
        return None
    if not readable or not isinstance(meta, dict) or meta.get("linked_session_key"):
        return None
    mode = _mode_verdict(meta.get("memory_mode"))
    app, origin = _line_text(meta, "app"), _line_text(meta, "origin")
    if mode is None or app is None or origin is None:
        return None
    return {
        "app": app,
        "origin": origin,
        "private": mode == _PRIVATE,
        "dispatched": bool(meta.get("created_by")),
        "agent": _committed_agent(key) or _short_text(meta.get("agent"), _AGENT_MAX),
        "created_at": _short_text(meta.get("created_at"), _CREATED_AT_MAX),
    }


def _committed_agent(key: str) -> str | None:
    """The agent a closed chat's execution record names, the one a restore runs on."""
    from kiro_crew.session_agent_selection import session_agent_selection_name

    try:
        return _short_text(session_agent_selection_name(key), _AGENT_MAX)
    except Exception:
        logger.debug("session ids: agent selection of %s unreadable", key, exc_info=True)
        return None


def _saved_facts_of(log: Any, keys: list[str]) -> dict[str, dict[str, Any] | None]:
    """:func:`_saved_facts` for every key in one worker hop."""
    return {key: _saved_facts(log, key) for key in keys}


def _live_workers(state: Any) -> dict[str, tuple[str, bool]] | None:
    """Each live slot's Crew Mode stamps as the slot frame sends them, or None on a fault.

    The frame's ``parent`` edges and the settled flag, as every other reader passes
    them (``chat_resume_all._crew_roots``), so an adopted worker counts as one.
    """
    from kiro_crew import crew_mode
    from kiro_crew.dashboard.session_control_parts.crew_filing import _frame_parents

    try:
        return crew_mode.live_stamps(
            state._slots, _frame_parents(state), settled=crew_mode.lineage_is_settled()
        )
    except Exception:
        logger.warning("session ids: Crew Mode stamps unavailable", exc_info=True)
        return None


def _live_facts(
    slots: list[Any], workers: dict[str, tuple[str, bool]] | None
) -> dict[str, Any] | None:
    """What the live slots on one key say, or None when one of them rules the key out.

    With no stamps (*workers* None) no live slot's worker status can be told, so the
    key is ruled out.
    """
    if workers is None:
        return None
    private = False
    for slot in slots:
        mode = _mode_verdict(getattr(slot, "memory_mode", None))
        if mode is None or workers.get(getattr(slot, "key", ""), ("", False))[0]:
            return None
        private = private or mode == _PRIVATE
    first = slots[0]
    return {
        "private": private,
        "dispatched": any(
            getattr(slot, "_created_by", "") or getattr(slot, "_saved_created_by", "")
            for slot in slots
        ),
        "agent": _short_text(getattr(first, "agent", ""), _AGENT_MAX),
        "created_at": _short_text(getattr(first, "created_at", ""), _CREATED_AT_MAX),
    }


def _app_sees_live(slots: list[Any], app: str, scope: frozenset[str], state: Any) -> bool:
    """The sids route's own decision, for every live slot on the key."""
    from kiro_crew.dashboard import ws_event_scope
    from kiro_crew.dashboard.slot_ownership import _foreign_binding_reason

    for slot in slots:
        if not ws_event_scope.app_sees_slot(slot, app, scope, state):
            return False
        if getattr(slot, "_app", "") and _foreign_binding_reason(slot):
            return False
    return True


def _answer_row(row: dict[str, Any], facts: dict[str, Any], closed: bool) -> dict[str, Any]:
    """The listed fields of one chat, and no other."""
    answer: dict[str, Any] = {
        "key": row["key"],
        "sid": row["sid"],
        "discarded_sid": row["discarded_sid"],
        "sid_history": [
            {"sid": item["sid"], "provider": item["provider"], "until": item["until"]}
            for item in row["history"]
        ],
        "sid_history_full": row["full"],
        "provider": row["provider"],
        "agent": _short_text(row["agent_override"], _AGENT_MAX) or facts["agent"],
        "created_at": facts["created_at"],
        "closed": closed,
    }
    if LIST_DISPATCHED:
        answer["dispatched"] = facts["dispatched"]
    return answer


def _row_sids(row: dict[str, Any]) -> set[str]:
    """Every id *row* holds: current, discarded and past."""
    held = {item["sid"] for item in row["history"]}
    held.update(sid for sid in (row["sid"], row["discarded_sid"]) if sid)
    return held


def _sent_sids(request: web.Request) -> tuple[list[str] | None, web.Response | None]:
    """The distinct ``sid`` values sent, in order; None when none was sent; or the 400."""
    raw = request.query.getall("sid", [])
    if not raw:
        return None, None
    if len(raw) > MAX_SIDS:
        return None, web.json_response(
            {"error": f"at most {MAX_SIDS} sid values", "code": "too_many_sids"}, status=400
        )
    sent: list[str] = []
    for value in raw:
        sid = bounded_session_id(value)
        if not sid:
            return None, web.json_response(
                {"error": "sid must be a session id", "code": "bad_sid"}, status=400
            )
        if sid not in sent:
            sent.append(sid)
    return sent, None


async def _own_entry_held(app: str) -> bool:
    """Whether *app*'s owner-approved ``permissions.api`` list holds this route's exact entry."""
    from kiro_crew.dashboard import token_auth

    entry = token_auth.EXACT_API_ENTRY_MARK + ROUTE
    try:
        approved = await asyncio.to_thread(token_auth._app_api_allowlist, app)
    except Exception:
        logger.debug("session ids: approved entries of %r unreadable", app, exc_info=True)
        return False
    return entry in approved


async def api_chat_session_ids(request: web.Request) -> web.Response:
    """GET /api/chat/session-ids[?sid=<id>...] -- ``{"chats": [...]}``, one row per listed chat.

    Each row is ``key``, ``sid``, ``discarded_sid``, ``sid_history`` (each
    ``{sid, provider, until}``, oldest first), ``sid_history_full``, ``provider``,
    ``agent``, ``created_at``, ``closed`` and, while :data:`LIST_DISPATCHED` is on,
    ``dispatched``. With up to :data:`MAX_SIDS` ``sid`` values, ``chats`` keeps the
    chats a sent id belongs to and ``private_sids`` lists the sent ids that belong
    to a private chat; an id two chats the caller may see hold names neither.
    """
    from kiro_crew.dashboard.slot_ownership import _declared_slot_scope

    state = request.app["state"]
    # An app claim makes the caller that app whatever carried it, an internal-secret
    # call included; an empty claim reached here only as the owner (the checkpoint).
    request_app = str(request.get("app") or "")
    as_app = bool(request_app)
    scope: frozenset[str] | None = None
    if as_app:
        if not await _own_entry_held(request_app):
            return _app_not_found(request_app, _OPERATION, ROUTE, "no approved entry of its own")
        scope = await _declared_slot_scope(request_app)
        if scope is None:
            return _app_not_found(request_app, _OPERATION, ROUTE, "app disabled")
    sent, refusal = _sent_sids(request)
    if refusal is not None:
        return refusal

    rows = state.sessions._session_map.sid_rows()
    if sent is not None:
        wanted = set(sent)
        rows = [row for row in rows if _row_sids(row) & wanted]
    live: dict[str, list[Any]] = {}
    for slot in list(state._slots.values()):
        live.setdefault(effective_session_key(slot), []).append(slot)
    workers = _live_workers(state)
    log = getattr(state, "conversation_log", None)
    closed_keys = [row["key"] for row in rows if row["key"] not in live]
    saved: dict[str, dict[str, Any] | None] = {}
    if closed_keys and log is not None:
        saved = await asyncio.to_thread(_saved_facts_of, log, closed_keys)

    judged: list[tuple[dict[str, Any], dict[str, Any], bool]] = []
    for row in rows:
        slots = live.get(row["key"])
        closed = slots is None
        facts = saved.get(row["key"]) if closed else _live_facts(slots or [], workers)
        if facts is None or (facts["dispatched"] and not LIST_DISPATCHED):
            continue
        if scope is not None:
            from kiro_crew.dashboard import ws_event_scope

            if closed:
                if not ws_event_scope.app_sees_saved_chat(
                    facts["app"], facts["origin"], request_app, scope, state
                ):
                    continue
            elif not _app_sees_live(slots or [], request_app, scope, state):
                continue
        judged.append((row, facts, closed))

    caller = request_app or "dashboard"
    if sent is None:
        chats = [_answer_row(r, f, c) for r, f, c in judged if not (r["private"] or f["private"])]
        if as_app:
            _audit_app_allow(request_app, _OPERATION, f"chats={len(chats)}")
        return web.json_response({"chats": chats})

    chats, private_sids, listed = [], [], set()
    for sid in sent:
        holders = [item for item in judged if sid in _row_sids(item[0])]
        if len(holders) > 1:
            _audit_app_decision(caller, _OPERATION, f"sid matches={len(holders)}", "ambiguous")
            continue
        if not holders:
            continue
        row, facts, closed = holders[0]
        if row["private"] or facts["private"]:
            private_sids.append(sid)
        elif row["key"] not in listed:
            listed.add(row["key"])
            chats.append(_answer_row(row, facts, closed))
    if as_app:
        _audit_app_allow(
            request_app, _OPERATION, f"chats={len(chats)} private_sids={len(private_sids)}"
        )
    return web.json_response({"chats": chats, "private_sids": private_sids})
