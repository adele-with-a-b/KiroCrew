"""The owner's typed message in a front chat reaches its seat, and the command that links them.

The send handler asks :func:`seat_gate` once, right after it has decided whether the
owner typed the send and before it touches the chat the send names. The gate answers
``None`` for every ordinary send, so the handler goes on as before. It answers the
send itself in two cases, both only for the owner's own typed message
(``responsive_chat.owner_typed``, the test the owner's cut uses):

* the message is the link command, ``/front`` (:func:`link_command`): the gateway
  sets, shows or removes the link between this chat and its front. No agent runs,
  and no agent has a tool that does this;
* the chat is a recorded front (``seat_front.is_front``): :func:`deliver` hands the
  message to the seat. No agent runs in the front, whatever becomes of the line.

A line typed in a recorded front either reaches the seat or the owner is told that
it did not (:func:`_not_sent`): the owner's row, then one notice with the reason and
what to do. That is the answer when the seat is not open, when the record does not
match the two chats, when either chat fails a condition the link was set under
(checked again at every delivery, :func:`_link_state`), and when the seat
closes while the line is on its way. A slash command typed in a front is never
passed on and acts on nothing, in the seat or in the front: the seat's commands
(clear, compact, a goal) are typed in the seat. ``/front`` is the one exception.

Delivery is the seat's own send path, entered again with the same authenticated
request whose body now names the seat. The handler decides the owner's standing
from the same credentials a second time, so the seat gets exactly what a message
typed in its own chat gets: steered into a running turn, with the owner's cut armed
when Crew started that turn; a new turn when the seat is idle; the owner's next turn
when the running turn cannot take a steer.

Before that, the message is held as owed on the seat
(``chat_delivery_owner_steer.hold_front_message``) until the seat's send path has
it, so a restart in between hands it back once, and one ``order`` is written on the
seat's board (``handlers.seat_front_order.record_order``). The delivery waits for
that write only :data:`ORDER_WAIT_S`: past it the line goes to the seat and the
write finishes on its own. The end of the hold is written down at once
(:func:`_release`). A send the open seat refuses, or one that fails, becomes the
owner's queued message there.

Anything that reaches a front any other way is the front's own message: an agent's
send or note, an app, a cron, a queued copy run later, a card. None of them passes
``owner_typed``, and nothing else calls :func:`deliver`.

Each delivery has one id, minted here (``frontSend``). The seat owes the front its
answer to that id, and ``seat_front_answer`` copies it into the front as rows no
model reads.

"Seat" and "front" are this module's words. No line the owner reads uses them, the
command aside: each names the linked chat by its title and its key and calls the
chat it is read in "this chat" (:func:`_names`).
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import secrets
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import chat_delivery_owner_steer as owner_steer
from kiro_crew.dashboard import seat_front
from kiro_crew.history_schema import GATEWAY_ANSWERED_META_KEY, HUMAN_TURN_META_KEY

logger = logging.getLogger(__name__)

#: The owner's link command, typed in the seat's own chat: ``/front <chat>`` sets the
#: front, ``/front off`` removes it (from the seat or from the front), bare ``/front``
#: says what is linked.
COMMAND = "/front"
COMMAND_OFF = "off"

#: Row meta on the seat's row for a message typed in its front: the front's key.
#: Written by the gateway after the seat's send path took the message. Display only.
FRONT_CHAT_META = "frontChat"
#: Row meta on the front's own row for a message handed to a seat: the seat's key.
SENT_TO_SEAT_META = "sentToSeat"
#: Row meta naming one delivery, minted by the gateway: on the front's own row, on
#: the seat's row or queued entry, and on the durable copies in between. The copy of
#: the seat's answer is tied to it (``seat_front_answer``). No send can set it, nor
#: the two keys above (``chat_handlers.RESERVED_ROW_META_KEYS``).
FRONT_SEND_META = "frontSend"

#: Request key set while the send handler runs again for the seat, so the gate lets
#: that second pass through. Holds the front's key.
_DELIVERING = "kirocrew_seat_front_delivering"


# What the owner reads. Every line names the linked chat by its title and its key
# (:func:`_names`) and calls the chat it is read in "this chat". ``{seat}`` and
# ``{front}`` name the two chats, ``{seat_it}`` and ``{front_it}`` name them again
# once the sentence has said which chat it means.

# How the seat took a message, and what the front's notice says for each.
TAKEN_CUT = "cut"
TAKEN_JOINED = "joined"
TAKEN_STARTED = "started"
TAKEN_QUEUED = "queued"
TAKEN_STOPPED = "stopped"
TAKEN_HELD = "held"
TAKEN_NOT_SENT = "not_sent"
_NOTICES = {
    TAKEN_CUT: "Sent to {seat}. It goes first there: the running work is stopped for it.",
    TAKEN_JOINED: "Sent to {seat}. It joined the turn running there.",
    TAKEN_STARTED: "Sent to {seat}. A turn started there for it.",
    TAKEN_QUEUED: "Sent to {seat}. It waits there as the owner's next turn.",
    TAKEN_STOPPED: "Sent to {seat}, where a Stop ended it before it ran.",
    TAKEN_HELD: (
        "Not delivered to {seat} yet: {why}. It is kept for that chat as the owner's "
        "queued message and runs there at the next chance."
    ),
}
_NOT_TAKEN = "that chat could not take it"
_NO_ORDER = " That chat's board holds no record of it: {why}."
#: The order write's own reasons (``handlers.seat_front_order``), in plain words.
_NO_ORDER_WHY = {
    "crew_log_off": "the crew log is switched off",
    "crew_log_unit_unknown": "the crew log has no open record for that chat",
    "no_board": "that chat has no board",
    "order_too_large": "the line is too long for one board record",
}
_NO_ORDER_OTHER = "the write did not finish"
_LATE_NO_ORDER = (
    "A line sent from here was delivered to {seat}, but that chat's board holds no "
    "record of it: {why}."
)

#: How long a delivery waits for the order to be written. A busy board lock or crew
#: log writer can hold that write longer than a page waits for its send to be
#: answered, so past this the line goes to the seat and the write finishes on its own.
ORDER_WAIT_S = 2.0
#: Order writes still running, held so the loop does not drop them.
_ORDER_WRITES: "set[asyncio.Future[Any]]" = set()

# A line typed in a recorded front that goes to no seat: code -> (why, what to do).
# The codes a link is refused with name the same conditions at a delivery.
NOT_SENT_COMMAND = "seat_front_command"
NOT_SENT_SEAT_CLOSED = "seat_front_seat_closed"
NOT_SENT_FRONT_CLOSED = "seat_front_front_closed"
NOT_SENT_STALE = "seat_front_stale"
NOT_SENT_CLOSED_MEANWHILE = "seat_front_seat_closed_meanwhile"
NOT_SENT_FILES = "seat_front_files_only"
_UNLINK = "Type /front off here to remove the link."
_REOPEN = (
    "Open that chat from History and type the line again, or type /front off here to "
    "make this an ordinary chat."
)
_NOT_SENT_WHY = {
    NOT_SENT_SEAT_CLOSED: ("{seat_it} is not open", _REOPEN),
    NOT_SENT_FRONT_CLOSED: ("{front_it} is not open", _UNLINK),
    NOT_SENT_STALE: (
        "the link was set for a chat that has since been replaced",
        "Type /front off here. Then type /front and this chat's key in {seat}.",
    ),
    NOT_SENT_CLOSED_MEANWHILE: (
        "{seat_it} closed before it took the line",
        "Open that chat from History. If the line is not waiting there, type it again.",
    ),
    "seat_front_not_a_seat": (
        "{seat_it} is no longer a persistent conductor mode chat that owns a board",
        _UNLINK,
    ),
    "seat_front_owns_board": ("{front_it} now owns a board of its own", _UNLINK),
    "seat_front_is_worker": ("{front_it} is now bound to a work item", _UNLINK),
    "seat_front_not_owners_own": ("{front_it} is now run for another caller", _UNLINK),
    "seat_front_has_check_in": ("{front_it} has a check-in armed", _UNLINK),
}
_NOT_SENT_OTHER = ("{front_it} no longer meets the conditions the link was set under", _UNLINK)
_NOT_SENT = "This line did not reach {seat}: {why}. No turn ran for it here. {then}"
_COMMAND_NOT_SENT = (
    "A line that starts with / is not passed on to {seat}, and this one did nothing "
    "here. If it is a command, type it in that chat; if not, start the line with "
    "another word. Only /front works here."
)
_FILES_NOT_SENT = (
    "Files alone are not passed on to {seat}, and no turn ran for them here. Type a "
    "line with the files, or add them in that chat."
)
_LINKED = (
    "{front} is now linked to this chat. What the owner types there reaches this chat "
    "as if typed here, except slash commands."
)
_UNLINKED = (
    "The link between {seat} and {front} is removed. Messages typed in {front} stay "
    "in it from now on."
)
_LINK_LINE = "Lines the owner types in {front} reach {seat}."
_LINK_BROKEN = " Right now they do not: {why}. Type /front off to remove the link."

# The link command's refusals: code -> the plain line the owner reads. ``{linked}``
# names the chat a link already holds.
REFUSALS = {
    "seat_front_not_a_seat": (
        "Only a persistent conductor mode chat that owns a board can have a second "
        "chat linked to it with /front. This chat is not one."
    ),
    "seat_front_not_found": "No open chat has that key or that exact title.",
    "seat_front_ambiguous": "More than one open chat has that title. Use the chat's key.",
    "seat_front_is_seat": "A chat cannot be linked to itself.",
    "seat_front_owns_board": (
        "That chat owns a board of its own, so it cannot be linked to this chat."
    ),
    "seat_front_is_worker": (
        "That chat is bound to a work item, so it cannot be linked to this chat."
    ),
    "seat_front_not_owners_own": (
        "That chat was opened for another caller, not by the owner, so it cannot be "
        "linked to this chat."
    ),
    "seat_front_seat_taken": (
        "This chat already has {linked} linked to it. Remove that link first with /front off."
    ),
    "seat_front_front_taken": "That chat is already linked to {linked}.",
    "seat_front_has_check_in": (
        "That chat has a check-in armed. Stop it first: no check-in runs in a chat "
        "linked with /front."
    ),
    "seat_front_none": "No chat is linked to this chat with /front.",
    "seat_front_not_written": "The link could not be written. Nothing changed.",
}


# ── the gate ──────────────────────────────────────────────────────────────


async def seat_gate(
    request: web.Request, key: str, body: Any, owner_sent: bool
) -> web.StreamResponse | None:
    """The send handler's one question: is this send answered here? ``None`` when not.

    *key* is the chat the send names, *body* the parsed request and *owner_sent* the
    handler's own decision that the owner sent it. The startup restore's refusal
    comes first, exactly as before this gate existed.
    """
    # circular import: chat_handlers imports this module's gate at module level.
    from kiro_crew.dashboard import card_send, chat_handlers, responsive_chat

    if not key:
        return None
    state = request.app["state"]
    _watch_turns(state)
    refused = await chat_handlers._loading_refusal(request, state, key)
    if refused:
        return refused
    if request.get(_DELIVERING) is not None or not isinstance(body, dict):
        return None
    typed = bool(owner_sent) and not card_send.claims_card_origin(body)
    if not responsive_chat.owner_typed(request, typed):
        return None
    message = body.get("message")
    slot = state._slots.get(key)
    if not isinstance(message, str) or slot is None:
        return None
    message = message.strip()
    if not message:
        # Files with no words: the handler refuses a send with no text, and in a
        # recorded front the owner is told why nothing went anywhere.
        if seat_front.is_front(key) and _files_of(body):
            return await _not_sent(state, slot, "", body, NOT_SENT_FILES)
        return None
    if message == COMMAND or message.startswith(COMMAND + " "):
        return await link_command(request, state, slot, message, body)
    if not seat_front.is_front(key):
        return None
    # From here the chat is a recorded front: the line reaches the seat or the
    # owner is told it did not. No turn of the front's own runs for it either way.
    if message.startswith("/"):
        return await _not_sent(state, slot, message, body, NOT_SENT_COMMAND)
    seat, code = await _link_state(state, key)
    if seat is None:
        return await _not_sent(state, slot, message, body, code)
    return await deliver(request, state, slot, seat, message, body)


def _watch_turns(state: Any) -> None:
    """Have the answer's copier observe this process's turns. Never raises."""
    try:
        from kiro_crew.dashboard import seat_front_answer

        seat_front_answer.watch(state)
    except Exception:  # noqa: BLE001 - a send is never refused over the copier
        logger.warning("seat front: the turn observer is not registered", exc_info=True)


# ── rows ──────────────────────────────────────────────────────────────────


def _files_of(body: dict[str, Any]) -> dict[str, list[str]]:
    """The attachment lists a send carries in its ``meta``."""
    from kiro_crew.dashboard.chat_attachment_meta import attachment_meta

    meta = body.get("meta")
    return attachment_meta(meta if isinstance(meta, dict) else None)


def _send_id(body: dict[str, Any]) -> str | None:
    from kiro_crew.dashboard.chat_delivery import normalize_send_id

    meta = body.get("meta")
    return normalize_send_id(meta.get("sendId")) if isinstance(meta, dict) else None


def _owner_row(state: Any, slot: Any, message: str, body: dict[str, Any], **meta: Any) -> str:
    """Write the owner's typed *message* as their own row in *slot*; answers its ``mid``.

    No turn runs for it, and the row says so (``GATEWAY_ANSWERED_META_KEY``), so the
    chat reads as ready, not interrupted, live and after a restore. A send that
    carries the composer's id is echoed to the open tabs, which match it to the
    bubble the composer drew.
    """
    from kiro_crew.dashboard.state import append_and_surface

    send_id = _send_id(body)
    row_meta: dict[str, Any] = {HUMAN_TURN_META_KEY: True, GATEWAY_ANSWERED_META_KEY: True, **meta}
    if send_id:
        row_meta["sendId"] = send_id
    row = append_and_surface(
        state, slot, "user", message, "msg msg-u", meta=row_meta, broadcast_user=bool(send_id)
    )
    return str((row.get("meta") or {}).get("mid") or "")


def _notice(state: Any, slot: Any, text: str) -> None:
    """One gateway notice row in *slot*, under the owner's row. Never raises."""
    from kiro_crew.dashboard.state import append_and_surface

    try:
        append_and_surface(state, slot, "notice", text, "msg msg-info")
        state.push_slots_update()
    except Exception:  # noqa: BLE001 - the message is already where it goes
        logger.warning("seat front: notice not written in %s", slot.key, exc_info=True)


async def _turn_over(state: Any, slot: Any) -> None:
    """Tell the open pages that this send is over in *slot*: no turn runs for it there.

    The page that sent it holds its message box for a turn until a ``chat_done``
    frame names the chat, and reads no "not running" from a slot list meanwhile.
    The answer to the send is the ordinary accepted one (``ok``, ``slot``,
    ``mid``), so the page confirms its row; this frame, the one a turn refused at
    its entry sends after its row, then frees the box. It says ``continuing``:
    nothing finished here, so no chime, toast or banner rings for it. Not sent
    while a turn of the chat's own runs: that turn's end sends its own. Never raises.
    """
    if getattr(slot, "turn_running", False) or getattr(slot, "running", False):
        return
    from kiro_crew.dashboard import chat_utils

    try:
        frame = await chat_utils.chat_done_payload(state, slot, continuing=True)
        state.broadcast_ws("chat_done", frame)
    except Exception:  # noqa: BLE001 - the rows are written; a slot refresh settles the page
        logger.warning("seat front: turn-over frame not sent for %s", slot.key, exc_info=True)


def _audit(key: str, operation: str, outcome: str, *, resources: str = "", error: str = "") -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=key or "unknown",
            tool_name=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - audit must never break the send
        logger.debug("SEL audit failed for %s", operation, exc_info=True)


def _answer(slot: Any, mid: str, **told: Any) -> web.Response:
    receipt: dict[str, Any] = {"ok": True, "slot": slot.key, "seat_front": told}
    if mid:
        receipt["mid"] = mid
    return web.json_response(receipt)


# ── the link command ──────────────────────────────────────────────────────


def _board_key(slot: Any) -> str:
    from kiro_crew import session_ledger

    return session_ledger.ledger_key(slot.key)


def _owns_board(slot: Any) -> bool:
    """Whether *slot* owns a work ledger. BLOCKING. Unreadable reads as owning one."""
    from kiro_crew import work_ledger

    try:
        return work_ledger.read_conductor(_board_key(slot), strict=True) is not None
    except Exception:  # noqa: BLE001 - fail closed for a front, open for nobody
        return True


def _is_bound_worker(slot: Any) -> bool:
    """Whether *slot* is the bound worker of a work item. BLOCKING. Unreadable: yes."""
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.handlers.remote_dispatch_routes import caller_is_bound_worker

    try:
        return bool(caller_is_bound_worker(effective_session_key(slot)))
    except Exception:  # noqa: BLE001 - an unreadable binding is a binding
        return True


def _owners_own_chat(slot: Any) -> bool:
    """Whether the owner opened *slot* as a plain chat of their own.

    Not opened for another caller (a session another chat created, a cron's), not
    handed to another session to manage, not an app's and not a crewmate's thread.
    """
    from kiro_crew import members
    from kiro_crew.dashboard import session_managers

    return not (
        owner_steer.opened_for_another_caller(slot)
        or session_managers.holder(slot)
        or getattr(slot, "_app", "")
        or getattr(slot, "mode", "") == members.DM_SLOT_MODE
        or getattr(slot, "executor", "") == "remote"
    )


def _has_check_in(slot: Any) -> bool:
    from kiro_crew.autonudge import get_instance

    service = get_instance()
    loop = service.get_by_slot(slot.key) if service is not None else None
    return loop is not None and bool(getattr(loop, "active", False))


def _find_chat(state: Any, named: str) -> tuple[Any, str]:
    """The open chat *named* by key or by exact title: ``(slot, "")`` or ``(None, code)``."""
    slot = state._slots.get(named)
    if slot is not None:
        return slot, ""
    wanted = named.casefold()
    titled = [
        s for s in state._slots.values() if str(getattr(s, "title", "") or "").casefold() == wanted
    ]
    if len(titled) == 1:
        return titled[0], ""
    return None, "seat_front_ambiguous" if titled else "seat_front_not_found"


def _seat_refusal(seat: Any) -> str:
    """Why *seat* cannot have a front, or ``""``. BLOCKING."""
    from kiro_crew import crew_mode

    if (
        not _owners_own_chat(seat)
        or getattr(seat, "memory_mode", "persistent") != "persistent"
        or not crew_mode.slot_is_crew_mode_root(seat)
        or _is_bound_worker(seat)
        or not _owns_board(seat)
    ):
        return "seat_front_not_a_seat"
    return ""


def _front_refusal(seat: Any, front: Any) -> str:
    """Why *front* cannot be *seat*'s front, or ``""``. BLOCKING."""
    if front is seat or front.key == seat.key:
        return "seat_front_is_seat"
    if _owns_board(front):
        return "seat_front_owns_board"
    if _is_bound_worker(front):
        return "seat_front_is_worker"
    if not _owners_own_chat(front):
        return "seat_front_not_owners_own"
    held = seat_front.recorded_front(seat.key)
    if held and held != front.key:
        return "seat_front_seat_taken"
    other = seat_front.recorded_seat(front.key)
    if other and other != seat.key:
        return "seat_front_front_taken"
    if seat_front.is_front(seat.key):
        return "seat_front_not_a_seat"
    if _has_check_in(front):
        return "seat_front_has_check_in"
    return ""


async def _link_state(state: Any, front_key: str) -> tuple[Any, str]:
    """``(seat, "")`` when a line typed in the recorded front reaches its seat, else ``(None, code)``.

    Asked at every delivery, not only when the link is set: both chats open, the
    record naming their tab ids, and every condition a link is refused for. A seat
    that gave up its board, or a front that got a board, a work item or another
    caller since, forwards nothing.
    """
    seat = state._slots.get(seat_front.recorded_seat(front_key))
    front = state._slots.get(front_key)
    if seat is None:
        return None, NOT_SENT_SEAT_CLOSED
    if front is None:
        return None, NOT_SENT_FRONT_CLOSED
    if not seat_front.seat_of_front(state._slots, front_key):
        return None, NOT_SENT_STALE
    code = await asyncio.to_thread(_seat_refusal, seat)
    code = code or await asyncio.to_thread(_front_refusal, seat, front)
    return (None, code) if code else (seat, "")


def _named(state: Any, key: str) -> str:
    """The chat *key* as a notice names it: its title and its key, or the key alone."""
    title = str(getattr(state._slots.get(key), "title", "") or "").strip()
    return f'"{title}", key {key}' if title and title != key else f"with the key {key}"


def _names(state: Any, here: str, seat_key: str, front_key: str) -> dict[str, str]:
    """How a line read in the chat *here* names the two linked chats.

    The chat it is read in is "this chat"; the other one is named by its title and
    its key, then "that chat".
    """
    if here == seat_key:
        other = f"the chat {_named(state, front_key)}"
        return {
            "seat": "this chat",
            "seat_it": "this chat",
            "front": other,
            "front_it": "that chat",
        }
    other = f"the chat {_named(state, seat_key)}"
    return {"seat": other, "seat_it": "that chat", "front": "this chat", "front_it": "this chat"}


def _say(line: str, names: dict[str, str], **words: str) -> str:
    """*line* with the chats named, as a sentence. *words* are put in as they are."""
    text = line.format(**names, **words)
    return text[:1].upper() + text[1:]


def taken_notice(state: Any, front_key: str, seat_key: str, taken: str, why: str = "") -> str:
    """What the front's notice says for a line the seat took as *taken*."""
    names = _names(state, front_key, seat_key, front_key)
    # The reason is the other chat's own sentence or ours; the line ends it once.
    return _say(_NOTICES[taken], names, why=(why or _NOT_TAKEN).rstrip("."))


def not_sent_notice(state: Any, front_key: str, seat_key: str, code: str) -> str:
    """What the front's notice says for a line that went to no chat, for *code*."""
    names = _names(state, front_key, seat_key, front_key)
    if code == NOT_SENT_COMMAND:
        return _say(_COMMAND_NOT_SENT, names)
    if code == NOT_SENT_FILES:
        return _say(_FILES_NOT_SENT, names)
    why, then = _NOT_SENT_WHY.get(code, _NOT_SENT_OTHER)
    return _say(_NOT_SENT, names, why=why.format(**names), then=then.format(**names))


async def _link_line(state: Any, slot: Any, front_key: str, seat_key: str) -> str:
    """What bare ``/front`` answers in *slot*: the link, and whether lines pass over it."""
    names = _names(state, slot.key, seat_key or slot.key, front_key or slot.key)
    line = _say(_LINK_LINE, names)
    _seat, code = await _link_state(state, front_key or slot.key)
    if not code:
        return line
    why = _NOT_SENT_WHY.get(code, _NOT_SENT_OTHER)[0]
    return line + _LINK_BROKEN.format(why=why.format(**names))


async def _not_sent(
    state: Any, front: Any, message: str, body: dict[str, Any], code: str
) -> web.Response:
    """Answer a line typed in the recorded *front* that goes to no seat.

    The owner's row stays, then one notice says why and what to do. No agent turn
    runs for it, in the front or in the seat, no order is written, and nothing is
    queued on any chat.
    """
    files = _files_of(body) if code == NOT_SENT_FILES else {}
    mid = _owner_row(state, front, message, body, **files)
    seat_key = seat_front.recorded_seat(front.key)
    text = not_sent_notice(state, front.key, seat_key, code)
    _audit(front.key, "seat_front.deliver", "denied", resources=seat_key, error=code)
    _notice(state, front, text)
    await _turn_over(state, front)
    return _answer(front, mid, seat=seat_key, taken=TAKEN_NOT_SENT, refused=code, order=None)


async def link_command(
    request: web.Request, state: Any, slot: Any, message: str, body: dict[str, Any]
) -> web.Response:
    """Answer the owner's ``/front`` typed in *slot*: set, show or remove the link.

    The owner's line stays as their row, followed by one notice saying what
    happened or the plain line of the refusal. No agent turn runs.
    """
    mid = _owner_row(state, slot, message, body)
    named = message[len(COMMAND) :].strip()
    code, told, linked = "", "", ""
    async with seat_front.LINK_LOCK:
        if not named:
            front = seat_front.recorded_front(slot.key)
            seat = seat_front.recorded_seat(slot.key)
            if front or seat:
                told = await _link_line(state, slot, front, seat)
            else:
                code = "seat_front_none"
        elif named.casefold() == COMMAND_OFF:
            seat_key = slot.key if seat_front.recorded_front(slot.key) else ""
            seat_key = seat_key or seat_front.recorded_seat(slot.key)
            if not seat_key:
                code = "seat_front_none"
            else:
                names = _names(state, slot.key, seat_key, seat_front.recorded_front(seat_key))
                try:
                    await seat_front.unlink(seat_key)
                    told = _say(_UNLINKED, names)
                except Exception:  # noqa: BLE001 - the notice says so
                    logger.warning("seat front: unlink of %s failed", seat_key, exc_info=True)
                    code = "seat_front_not_written"
        else:
            front_slot, code = _find_chat(state, named)
            code = code or await asyncio.to_thread(_seat_refusal, slot)
            if not code and front_slot is not None:
                code = await asyncio.to_thread(_front_refusal, slot, front_slot)
            if not code and front_slot is not None:
                try:
                    await seat_front.link(slot, front_slot)
                    told = _say(_LINKED, _names(state, slot.key, slot.key, front_slot.key))
                except Exception:  # noqa: BLE001 - the notice says so
                    logger.warning("seat front: link of %s failed", slot.key, exc_info=True)
                    code = "seat_front_not_written"
            if code == "seat_front_seat_taken":
                linked = seat_front.recorded_front(slot.key)
            elif code == "seat_front_front_taken" and front_slot is not None:
                linked = seat_front.recorded_seat(front_slot.key)
    _audit(
        slot.key, "seat_front.link", "denied" if code else "allowed", resources=named, error=code
    )
    refusal = REFUSALS[code].format(linked=f"the chat {_named(state, linked)}") if code else ""
    _notice(state, slot, refusal or told)
    await _turn_over(state, slot)
    return _answer(slot, mid, command=True, refused=code or None)


# ── delivery ──────────────────────────────────────────────────────────────


def _seat_state(request: web.Request, seat: Any) -> str:
    """What a typed message would meet in *seat* now: the notice's words for a steer."""
    from kiro_crew.dashboard import responsive_chat

    if responsive_chat.owner_cut_claim(request, seat, True) is not None:
        return TAKEN_CUT
    return TAKEN_JOINED


def _how_taken(resp: Any, running: str) -> tuple[str, str]:
    """``(taken, why)`` from the seat's own answer to the send; ``("", why)`` when refused."""
    status = getattr(resp, "status", 500)
    receipt: Any = None
    if isinstance(resp, web.Response) and resp.content_type == "application/json":
        try:
            receipt = json.loads(resp.text or "{}")
        except ValueError:
            receipt = None
    if status >= 400:
        why = receipt.get("error") if isinstance(receipt, dict) else None
        return "", str(why or f"that chat answered {status}")
    if isinstance(receipt, dict):
        if receipt.get("stopped"):
            return TAKEN_STOPPED, ""
        if receipt.get("steered") is True:
            return running, ""
        if receipt.get("queued") is True:
            return TAKEN_QUEUED, ""
    return TAKEN_STARTED, ""


def _seat_has(seat: Any, message: str, send_id: str) -> bool:
    """Whether *seat*'s own records already hold the delivery *send_id* of *message*.

    Told by the delivery's own id on a row or a queued entry, never by the text: an
    identical text the owner typed in the seat itself is another message.
    """
    for holder in (getattr(seat, "_queue", None) or (), getattr(seat, "messages", None) or ()):
        for entry in holder:
            meta = entry.get("meta") if isinstance(entry, dict) else None
            if isinstance(meta, dict) and meta.get("sendId") == send_id:
                return True
    return False


def _stamp_front(seat: Any, message: str, send_id: str, front_key: str) -> None:
    """Mark the seat's row, or its queued entry, with the front it was typed in.

    A steer the turn has not read yet has no row of its own to mark: its label
    rides the meta the steer seam keeps for it, which the row written when it is
    read, requeued or restored is built from. The delivery's id goes with the
    label, so a row a restart hands back still names its delivery.
    """
    stamp = {FRONT_CHAT_META: front_key, FRONT_SEND_META: send_id}
    if message in (getattr(seat, "_pending_steers", None) or ()):
        seat._steer_attachment_meta.setdefault(message, {}).update(stamp)
    for holder in (getattr(seat, "_queue", None) or (), getattr(seat, "messages", None) or ()):
        for entry in reversed(list(holder)):
            meta = entry.get("meta") if isinstance(entry, dict) else None
            if isinstance(meta, dict) and meta.get("sendId") == send_id:
                meta.update(stamp)
                return


def _queue_owed(state: Any, seat: Any, message: str, send_id: str, front_key: str) -> bool:
    """Queue *message* on *seat* as the owner's own next turn. Answers whether it is there."""
    from kiro_crew.dashboard.chat_delivery import queue_for_next_turn

    try:
        qid = queue_for_next_turn(
            state,
            seat,
            message,
            directive_user_origin=True,
            directive_owner_origin=True,
            composer_send=True,
            send_id=send_id,
        )
    except Exception:  # noqa: BLE001 - the hold stays, so the durable queue keeps it
        logger.warning(
            "seat front: could not queue the owed message on %s", seat.key, exc_info=True
        )
        return False
    for item in seat._queue:
        if item.get("id") == qid:
            item.setdefault("meta", {}).update(
                {FRONT_CHAT_META: front_key, FRONT_SEND_META: send_id}
            )
    return True


async def _send_to_seat(request: web.Request, seat: Any, front: Any, body: dict[str, Any]) -> Any:
    """Run the send handler again, with this same request, for *seat*.

    The request's parsed-body cache is the one thing changed: aiohttp keeps the
    body bytes it read, and the handler parses them again. The bytes are put back
    when the handler returns, and the marker tells the gate this pass is the seat's.
    """
    from kiro_crew.dashboard import chat_handlers

    original = request._read_bytes
    request._read_bytes = json.dumps(body).encode("utf-8")
    request[_DELIVERING] = front.key
    try:
        if await request.json() != body:
            raise RuntimeError("the request body could not be pointed at the seat")
        return await chat_handlers._api_chat_send(request)
    finally:
        request._read_bytes = original
        request.pop(_DELIVERING, None)


async def _write_order(
    state: Any, seat: Any, front: Any, message: str, delivery: str
) -> tuple[dict[str, str] | None, str]:
    """The order for *message* on *seat*'s board: ``(order, "")`` or ``(None, why)``. Never raises."""
    from kiro_crew.dashboard.handlers.seat_front_order import record_order

    try:
        return await record_order(state, _board_key(seat), front.key, message, id_salt=delivery)
    except Exception:  # noqa: BLE001 - the message still goes to the seat
        logger.warning("seat front: order for %s not written", seat.key, exc_info=True)
        return None, "not_recorded"


def _order_settled_late(
    state: Any, front: Any, seat_key: str, write: "asyncio.Future[Any]"
) -> None:
    """An order write that outlasted the delivery's wait has ended.

    The line was delivered without waiting for it. A write that landed needs no
    word; one that did not adds one notice to the front, if that chat is still open.
    """
    order, why = (None, "") if write.cancelled() else write.result()
    if order is None and state._slots.get(front.key) is front:
        names = _names(state, front.key, seat_key, front.key)
        why = _NO_ORDER_WHY.get(why, _NO_ORDER_OTHER)
        _notice(state, front, _say(_LATE_NO_ORDER, names, why=why))


def _release(state: Any, seat: Any, message: str) -> None:
    """End the hold on *message* and write that down at once.

    The hold's copy is on disk from the moment it was taken. Left there until the
    next periodic save, a gateway that stops right after a delivery would hand the
    line back a second time, beside the seat's own record of it.
    """
    if owner_steer.release_front_message(seat, message):
        from kiro_crew.dashboard.chat_delivery import start_queue_persist

        start_queue_persist(state, seat)


async def deliver(
    request: web.Request, state: Any, front: Any, seat: Any, message: str, body: dict[str, Any]
) -> web.Response:
    """Hand the owner's *message*, typed in *front*, to *seat*; answer the front's send.

    In order: the owner's row in the front; the hold that owes the message to the
    seat; one order on the seat's board, waited for :data:`ORDER_WAIT_S` at most;
    the seat's own send path; the notice in the front saying how the seat took it.
    """
    from kiro_crew.dashboard import seat_front_answer

    # Minted here and nowhere else: the one name of this line in both chats. The
    # seat owes the front its answer to it from now on.
    delivery = "front-" + secrets.token_hex(8)
    mid = _owner_row(
        state, front, message, body, **{SENT_TO_SEAT_META: seat.key, FRONT_SEND_META: delivery}
    )
    seat_front_answer.owe(state, seat, delivery, front.key)
    meta = dict(body["meta"]) if isinstance(body.get("meta"), dict) else {}
    meta["sendId"] = delivery
    # Only the words and what rides with them travel. Everything else in the body
    # is about the front: its agent, its theme, the revision of its own session a
    # send is based on. The seat's copy always asks for a steer, so it is never
    # left behind running work that could take it.
    seat_body = {"slot": seat.key, "steer": True, "message": message, "meta": meta}
    owner_steer.hold_front_message(
        state, seat, message, {FRONT_CHAT_META: front.key, FRONT_SEND_META: delivery}
    )
    write = asyncio.ensure_future(_write_order(state, seat, front, message, delivery))
    _ORDER_WRITES.add(write)
    write.add_done_callback(_ORDER_WRITES.discard)
    taken, why, closed = "", "", False
    try:
        # The hold covers the wait: a line whose order is still being written is
        # already owed to the seat, on disk.
        await asyncio.wait({write}, timeout=ORDER_WAIT_S)
        running = _seat_state(request, seat)
        taken, why = _how_taken(await _send_to_seat(request, seat, front, seat_body), running)
    except Exception:  # noqa: BLE001 - owed to the seat below; the notice says so
        logger.warning("seat front: delivery to %s failed", seat.key, exc_info=True)
    finally:
        # Until here the hold owes it; from here the seat's own records do. A send
        # the seat did not take becomes the owner's queued message there, unless
        # the seat's records already hold this delivery, or the seat closed during
        # the wait: nothing is queued on a chat that is not open.
        has = bool(taken) or _seat_has(seat, message, delivery)
        closed = not has and state._slots.get(seat.key) is not seat
        if closed:
            owner_steer.release_front_message(seat, message)
        elif has or _queue_owed(state, seat, message, delivery, front.key):
            _release(state, seat, message)
    order, no_order = None, ""
    if not write.done():
        write.add_done_callback(functools.partial(_order_settled_late, state, front, seat.key))
    elif not write.cancelled():
        order, no_order = write.result()
    if closed or taken == TAKEN_STOPPED:
        # No turn of the seat will run for it: no answer is owed.
        seat_front_answer.forget(seat, delivery)
    if closed:
        _audit(
            front.key,
            "seat_front.deliver",
            "denied",
            resources=seat.key,
            error=NOT_SENT_CLOSED_MEANWHILE,
        )
        _notice(
            state, front, not_sent_notice(state, front.key, seat.key, NOT_SENT_CLOSED_MEANWHILE)
        )
        await _turn_over(state, front)
        return _answer(
            front,
            mid,
            seat=seat.key,
            taken=TAKEN_NOT_SENT,
            refused=NOT_SENT_CLOSED_MEANWHILE,
            order=order["id"] if order else None,
        )
    _stamp_front(seat, message, delivery, front.key)
    text = taken_notice(state, front.key, seat.key, taken or TAKEN_HELD, why)
    if order is None and no_order:
        text += _NO_ORDER.format(why=_NO_ORDER_WHY.get(no_order, _NO_ORDER_OTHER))
    _audit(
        front.key, "seat_front.deliver", "allowed", resources=seat.key, error=taken or TAKEN_HELD
    )
    _notice(state, front, text)
    await _turn_over(state, front)
    return _answer(
        front,
        mid,
        seat=seat.key,
        taken=taken or TAKEN_HELD,
        order=order["id"] if order else None,
    )
