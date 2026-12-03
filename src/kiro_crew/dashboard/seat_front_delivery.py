"""The owner's typed message in a front chat reaches its seat, and the command that links them.

The send handler asks :func:`seat_gate` once, right after it has decided whether the
owner typed the send and before it touches the chat the send names. The gate answers
``None`` for every ordinary send, so the handler goes on as before. It answers the
send itself in two cases, both only for the owner's own typed message
(``responsive_chat.owner_typed``, the test the owner's cut uses):

* the message is the link command, ``/front`` (:func:`link_command`): the gateway
  sets, shows or removes the link between this chat and its front. No agent runs,
  and no agent has a tool that does this;
* the chat is a recorded front (``seat_front.seat_of_front``): :func:`deliver` hands
  the message to the seat. No agent runs in the front.

Delivery is the seat's own send path, entered again with the same authenticated
request whose body now names the seat. The handler decides the owner's standing
from the same credentials a second time, so the seat gets exactly what a message
typed in its own chat gets: steered into a running turn, with the owner's cut armed
when Crew started that turn; a new turn when the seat is idle; the owner's next turn
when the running turn cannot take a steer.

Before that, one ``order`` is written on the seat's board
(``handlers.seat_front_order.record_order``), and the message is held as owed on the
seat (``chat_delivery_owner_steer.hold_front_message``) until the seat's send path
has it, so a restart in between hands it back once. A send the seat refuses, or one
that fails, becomes the owner's queued message there.

Anything that reaches a front any other way is the front's own message: an agent's
send or note, an app, a cron, a queued copy run later, a card. None of them passes
``owner_typed``, and nothing else calls :func:`deliver`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import chat_delivery_owner_steer as owner_steer
from kiro_crew.dashboard import seat_front
from kiro_crew.history_schema import HUMAN_TURN_META_KEY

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

#: Request key set while the send handler runs again for the seat, so the gate lets
#: that second pass through. Holds the front's key.
_DELIVERING = "kirocrew_seat_front_delivering"


# How the seat took a message, and what the front's notice says for each.
TAKEN_CUT = "cut"
TAKEN_JOINED = "joined"
TAKEN_STARTED = "started"
TAKEN_QUEUED = "queued"
TAKEN_STOPPED = "stopped"
TAKEN_HELD = "held"
_NOTICES = {
    TAKEN_CUT: "Sent to the seat. It goes first there: the running work is stopped for it.",
    TAKEN_JOINED: "Sent to the seat. It joined the turn running there.",
    TAKEN_STARTED: "Sent to the seat. A turn started there for it.",
    TAKEN_QUEUED: "Sent to the seat. It waits there as the owner's next turn.",
    TAKEN_STOPPED: "Sent to the seat, where a Stop ended it before it ran.",
    TAKEN_HELD: (
        "Not delivered to the seat yet: {why}. It is kept for the seat as the owner's "
        "queued message and runs there at the next chance."
    ),
}
_NO_ORDER = " The seat's board holds no record of it ({why})."

# The link command's refusals: code -> the plain line the owner reads.
REFUSALS = {
    "seat_front_not_a_seat": (
        "Only a persistent conductor mode chat that owns a board can have a front. "
        "This chat is not one."
    ),
    "seat_front_not_found": "No open chat has that key or that exact title.",
    "seat_front_ambiguous": "More than one open chat has that title. Use the chat's key.",
    "seat_front_is_seat": "A seat cannot be its own front.",
    "seat_front_owns_board": "That chat owns a board of its own, so it cannot be a front.",
    "seat_front_is_worker": "That chat is bound to a work item, so it cannot be a front.",
    "seat_front_not_owners_own": (
        "That chat was opened for another caller, not by the owner, so it cannot be a front."
    ),
    "seat_front_seat_taken": ("This seat already has a front. Remove it first with /front off."),
    "seat_front_front_taken": "That chat is already the front of another seat.",
    "seat_front_has_check_in": (
        "That chat has a check-in armed. Stop it first: a front gets no check-in."
    ),
    "seat_front_none": "No front is linked to this chat.",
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
    refused = await chat_handlers._loading_refusal(request, state, key)
    if refused:
        return refused
    if request.get(_DELIVERING) is not None or not isinstance(body, dict):
        return None
    typed = bool(owner_sent) and not card_send.claims_card_origin(body)
    if not responsive_chat.owner_typed(request, typed):
        return None
    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        return None
    message = message.strip()
    slot = state._slots.get(key)
    if slot is None:
        return None
    if message == COMMAND or message.startswith(COMMAND + " "):
        return await link_command(request, state, slot, message, body)
    seat = state._slots.get(seat_front.seat_of_front(state._slots, key))
    if seat is None:
        return None
    return await deliver(request, state, slot, seat, message, body)


# ── rows ──────────────────────────────────────────────────────────────────


def _send_id(body: dict[str, Any]) -> str | None:
    from kiro_crew.dashboard.chat_delivery import normalize_send_id

    meta = body.get("meta")
    return normalize_send_id(meta.get("sendId")) if isinstance(meta, dict) else None


def _owner_row(state: Any, slot: Any, message: str, body: dict[str, Any], **meta: Any) -> str:
    """Write the owner's typed *message* as their own row in *slot*; answers its ``mid``.

    No turn runs for it. A send that carries the composer's id is echoed to the
    open tabs, which match it to the bubble the composer drew.
    """
    from kiro_crew.dashboard.state import append_and_surface

    send_id = _send_id(body)
    row_meta: dict[str, Any] = {HUMAN_TURN_META_KEY: True, **meta}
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
    its entry sends after its row, then frees the box. Not sent while a turn of
    the chat's own runs: that turn's end sends its own. Never raises.
    """
    if getattr(slot, "turn_running", False) or getattr(slot, "running", False):
        return
    from kiro_crew.dashboard import chat_utils

    try:
        state.broadcast_ws("chat_done", await chat_utils.chat_done_payload(state, slot))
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


async def link_command(
    request: web.Request, state: Any, slot: Any, message: str, body: dict[str, Any]
) -> web.Response:
    """Answer the owner's ``/front`` typed in *slot*: set, show or remove the link.

    The owner's line stays as their row, followed by one notice saying what
    happened or the plain line of the refusal. No agent turn runs.
    """
    mid = _owner_row(state, slot, message, body)
    named = message[len(COMMAND) :].strip()
    code, told = "", ""
    async with seat_front.LINK_LOCK:
        if not named:
            front = seat_front.recorded_front(slot.key)
            seat = seat_front.recorded_seat(slot.key)
            if front:
                told = f"This seat's front is the chat {front}."
            elif seat:
                told = f"This chat is the front of the seat {seat}."
            else:
                code = "seat_front_none"
        elif named.casefold() == COMMAND_OFF:
            seat_key = slot.key if seat_front.recorded_front(slot.key) else ""
            seat_key = seat_key or seat_front.recorded_seat(slot.key)
            if not seat_key:
                code = "seat_front_none"
            else:
                try:
                    await seat_front.unlink(seat_key)
                    told = "The front is removed. Messages typed there stay there from now on."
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
                    told = (
                        f"The chat {front_slot.key} is now this seat's front. What the owner "
                        "types there reaches this chat as if typed here."
                    )
                except Exception:  # noqa: BLE001 - the notice says so
                    logger.warning("seat front: link of %s failed", slot.key, exc_info=True)
                    code = "seat_front_not_written"
    _audit(
        slot.key, "seat_front.link", "denied" if code else "allowed", resources=named, error=code
    )
    _notice(state, slot, REFUSALS[code] if code else told)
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
        return "", str(why or f"the seat answered {status}")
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
    read, requeued or restored is built from.
    """
    if message in (getattr(seat, "_pending_steers", None) or ()):
        seat._steer_attachment_meta.setdefault(message, {})[FRONT_CHAT_META] = front_key
    for holder in (getattr(seat, "_queue", None) or (), getattr(seat, "messages", None) or ()):
        for entry in reversed(list(holder)):
            meta = entry.get("meta") if isinstance(entry, dict) else None
            if isinstance(meta, dict) and meta.get("sendId") == send_id:
                meta[FRONT_CHAT_META] = front_key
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
            item.setdefault("meta", {})[FRONT_CHAT_META] = front_key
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


async def deliver(
    request: web.Request, state: Any, front: Any, seat: Any, message: str, body: dict[str, Any]
) -> web.Response:
    """Hand the owner's *message*, typed in *front*, to *seat*; answer the front's send.

    In order: the owner's row in the front; one order on the seat's board; the hold
    that owes the message to the seat; the seat's own send path; the notice in the
    front saying how the seat took it.
    """
    from kiro_crew.dashboard.handlers.seat_front_order import record_order

    mid = _owner_row(state, front, message, body, **{SENT_TO_SEAT_META: seat.key})
    delivery = "front-" + secrets.token_hex(8)
    try:
        order, no_order = await record_order(
            state, _board_key(seat), front.key, message, id_salt=delivery
        )
    except Exception:  # noqa: BLE001 - the message still goes to the seat
        logger.warning("seat front: order for %s not written", seat.key, exc_info=True)
        order, no_order = None, "not_recorded"
    meta = dict(body["meta"]) if isinstance(body.get("meta"), dict) else {}
    meta["sendId"] = delivery
    # Only the words and what rides with them travel. Everything else in the body
    # is about the front: its agent, its theme, the revision of its own session a
    # send is based on. The seat's copy always asks for a steer, so it is never
    # left behind running work that could take it.
    seat_body = {"slot": seat.key, "steer": True, "message": message, "meta": meta}
    owner_steer.hold_front_message(state, seat, message, {FRONT_CHAT_META: front.key})
    taken, why = "", "the seat's chat could not take it"
    try:
        running = _seat_state(request, seat)
        taken, why = _how_taken(await _send_to_seat(request, seat, front, seat_body), running)
    except Exception:  # noqa: BLE001 - owed to the seat below; the notice says so
        logger.warning("seat front: delivery to %s failed", seat.key, exc_info=True)
    finally:
        # Until here the hold owes it; from here the seat's own records do. A send
        # the seat did not take becomes the owner's queued message there, unless
        # the seat's records already hold this delivery.
        if not taken and not _seat_has(seat, message, delivery):
            if _queue_owed(state, seat, message, delivery, front.key):
                owner_steer.release_front_message(seat, message)
        else:
            owner_steer.release_front_message(seat, message)
    _stamp_front(seat, message, delivery, front.key)
    text = _NOTICES[taken or TAKEN_HELD].format(why=why)
    if order is None:
        text += _NO_ORDER.format(why=no_order)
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
