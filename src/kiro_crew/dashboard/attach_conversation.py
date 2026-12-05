"""POST /api/chat/slots/{slot}/attach-conversation -- continue an existing Claude conversation.

A conversation started in a terminal ``claude`` lives in
``~/.claude/projects/<folder>/<session id>.jsonl``. claude-agent-acp can load it by id
(``session/load``), and the turns a Crew chat adds are appended to the same file, so a
later ``claude --resume <id>`` in the terminal sees them. What Crew lacks is a way to
say which conversation a chat continues: this records it on a NEW chat, through the
same live-map join session transfer uses (``seed_conversation``), with the folder the
conversation ran in.

Refused unless the caller is the dashboard owner (never an app token), the chat exists, it has no conversation of its
own yet, it runs on Claude Code, the id is a UUID, exactly one transcript with that id exists, and no OTHER chat open
right now is already continuing it. The caller is
expected to close the terminal ``claude`` first (two writers on one transcript
interleave) and to set the chat's project folder to the returned ``cwd`` before the
first message: the adapter runs a loaded conversation in the folder it is given.

adele-with-a-b fork only.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew.agent_sdk.backend_identity import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers._shared import read_bounded_json, require_owner_dashboard_request
from kiro_crew.dashboard.session_transfer_layers import _slot_starts_on
from kiro_crew.dashboard.slot_ownership import slot_not_found

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import DashboardState

#: How far into a transcript to look for the folder it ran in.
_CWD_SCAN_LINES = 200


def _claude_projects_dir() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return Path(base) / "projects"


def find_transcript(sid: str) -> tuple[Path | None, str]:
    """The one transcript named *sid* and the cwd it records, or (None, reason)."""
    matches = [p for p in _claude_projects_dir().glob(f"*/{sid}.jsonl") if p.is_file()]
    if not matches:
        return None, "no Claude conversation with that id"
    if len(matches) > 1:
        return None, "more than one Claude conversation with that id"
    path = matches[0]
    with path.open(encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            if i >= _CWD_SCAN_LINES:
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            cwd = row.get("cwd") if isinstance(row, dict) else None
            if isinstance(cwd, str) and os.path.isabs(cwd):
                return path, cwd
    return None, "the conversation records no folder"


def _open_elsewhere(state: "DashboardState", sid: str, key: str) -> bool:
    """Whether a chat OTHER than *key*, open right now, has *sid* as its current conversation.

    Two chats on one conversation id are two writers on one transcript, and everything
    an installed app keys by the conversation id would be shared by both.

    OPEN is ``state._slots``: closing a chat pops its name out of that register
    (``chat_api/slot_lifecycle.py``) and reviving one writes it back
    (``chat_api/resume.py``), while leaving the session map row alone. So a CLOSED
    chat's row may still name the id, and re-opening an archived conversation in a new
    chat stays allowed -- only a live holder refuses.

    CURRENT is ``SessionMap.sid_record``'s ``sid``, which is the row's ``sid`` field
    alone. Deliberately not ``mapped_sid``: that falls back to ``discarded_sid``, so it
    reports a chat whose conversation was discarded, switched or stale-repaired as a
    holder, and an id that sits only in another chat's PAST must stay attachable.
    ``sid_history`` is out for the same reason. Reached as
    ``handlers/slot_sids.py`` reaches it; no disk, no mutation, so it is safe to call
    from the event loop under the slot lock.

    Every open chat is asked rather than ``find_key_by_sid``, which answers with the
    first row in map order: a closed holder coming first must not hide an open one.
    """
    smap = getattr(getattr(state, "sessions", None), "_session_map", None)
    if smap is None:
        return False
    for other in list(state._slots.values()):
        other_key = effective_session_key(other)
        if other_key == key:
            continue
        if smap.sid_record(other_key).get("sid") == sid:
            return True
    return False


async def api_chat_slot_attach_conversation(request: web.Request) -> web.Response:
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    # It reads the owner's own Claude transcripts, so the owner only: never an app token,
    # even one that owns the slot.
    if request.get("app", ""):
        return slot_not_found()
    denied = await require_owner_dashboard_request(request, "chat.slot_attach_conversation")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None
    raw = body.get("session_id")
    try:
        sid = str(uuid.UUID(str(raw)))
    except ValueError:
        return web.json_response(
            {"error": "session_id must be a UUID", "code": "invalid_session_id"}, status=400
        )
    if str(raw).lower() != sid:
        return web.json_response(
            {"error": "session_id must be a UUID", "code": "invalid_session_id"}, status=400
        )
    path, cwd_or_reason = find_transcript(sid)
    if path is None:
        return web.json_response(
            {"error": cwd_or_reason, "code": "transcript_not_found"}, status=404
        )
    if not await asyncio.to_thread(
        _slot_starts_on, effective_session_key(slot), ACP_BACKEND_CLAUDE
    ):
        return web.json_response(
            {"error": "this chat does not run on Claude Code", "code": "not_claude_chat"},
            status=409,
        )
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return web.json_response(
            {"error": "no live session manager", "code": "no_session_manager"}, status=503
        )
    async with slot._lock:
        if state._slots.get(name) is not slot:
            return slot_not_found()
        key = effective_session_key(slot)
        if sessions.mapped_sid(key):
            return web.json_response(
                {
                    "error": "this chat already has a conversation; attach to a new chat",
                    "code": "chat_has_conversation",
                },
                status=409,
            )
        # In the same locked section as the check above, with no await before the seed:
        # the read answers who holds the id now, and an await here would let a second
        # attach pass its own read before this one records the join.
        if _open_elsewhere(state, sid, key):
            return web.json_response(
                {
                    "error": (
                        "this conversation is already open in another chat; "
                        "continue there, or close that chat first"
                    ),
                    "code": "conversation_open_elsewhere",
                },
                status=409,
            )
        provider = provider_label_for_backend(ACP_BACKEND_CLAUDE)
        sessions.seed_conversation(key, sid, provider=provider, cwd=cwd_or_reason)
    return web.json_response(
        {"slot": name, "session_id": sid, "cwd": cwd_or_reason, "transcript": str(path)}
    )
