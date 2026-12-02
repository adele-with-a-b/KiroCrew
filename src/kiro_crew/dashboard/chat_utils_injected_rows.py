"""The rows the runner puts into a slot's queue and transcript, and how they are told apart.

The synthetic recovery instructions the runner injects, the structural kinds of its
notices, app messages, cron notifications and sub-agent deliveries, the recovery payload
a replay carries, and the queue operations that pick the next message or edit and
remove a queued placeholder.

Served through :mod:`kiro_crew.dashboard.chat_utils`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from enum import Enum
from typing import Any

from kiro_crew.dashboard.answers_meta import ANSWERS_META_KEY
from kiro_crew.dashboard.slot_queue_repository import ATTACHMENT_META_KEYS, source_channels_of
from kiro_crew.dashboard.state import (
    BUSY_RECOVERY_PREFIX,
    COMPACTION_RECOVERY_PREFIX,
    CONN_RECOVERY_PREFIX,
    CRON_NOTIFY_PREFIX,
    EMPTY_RESPONSE_RECOVERY_PREFIX,
    POSTTOKEN_RECOVERY_PREFIX,
    PROMISE_ONLY_RECOVERY_PREFIX,
    SUBAGENT_COMPLETION_PREFIXES,
)


def _remove_queued_by_id(messages: list[dict], queue_id: str) -> bool:
    """Remove a 'queued' placeholder by its queue id.

    Two spellings, matching the two twin shapes: the cron twin stores
    ``queue_id`` in a JSON ``cls``, while the app twin wears a plain CSS
    ``cls`` and carries ``queueId`` in ``meta`` (the hydration spelling) —
    a cls-only match leaves an unreapable ghost row for every app message
    queued behind a live turn.
    """
    for i, m in enumerate(messages):
        if m.get("role") != "queued":
            continue
        meta = m.get("meta")
        if isinstance(meta, dict) and meta.get("queueId") == queue_id:
            del messages[i]
            return True
        try:
            cls = json.loads(m.get("cls", "{}"))
            if cls.get("queue_id") == queue_id:
                del messages[i]
                return True
        except (json.JSONDecodeError, TypeError):
            pass
    return False


def _queued_row_id(m: dict) -> str | None:
    """The queue id of a 'queued' placeholder, or ``None`` when it has none.

    Two spellings, matching the two twin shapes: the cron twin stores
    ``queue_id`` in a JSON ``cls``, while the app twin wears a plain CSS
    ``cls`` and carries ``queueId`` in ``meta`` (the hydration spelling).
    The reorder matches through here, so it re-seats an app twin's row as
    well as a cron twin's. Only a string is an id: a malformed restored value
    (a list, say) reads as no id rather than raising mid-operation, and a row
    whose ``meta`` names an id is never re-matched by its ``cls``.
    """
    if m.get("role") != "queued":
        return None
    meta = m.get("meta")
    if isinstance(meta, dict) and meta.get("queueId"):
        qid = meta["queueId"]
        return qid if isinstance(qid, str) else None
    try:
        qid = json.loads(m.get("cls", "{}")).get("queue_id")
    except (json.JSONDecodeError, TypeError, AttributeError):
        return None
    return qid if isinstance(qid, str) else None


def _reorder_queued_rows(messages: list[dict], order: list[str]) -> None:
    """Re-seat the 'queued' placeholders so they follow *order* (queue ids).

    The rows named in *order* come first in that order, then any other queued
    rows in their existing order; every non-queued row keeps its place ahead of
    them. Matched through ``_queued_row_id``. Shared by the queue card's reorder
    route and ``session_queue``'s move, so the two cannot disagree about where a
    moved entry's row lands.
    """
    order = list(dict.fromkeys(order))  # one row per id, at its first place
    queued_msgs = [m for m in messages if m.get("role") == "queued"]
    other_msgs = [m for m in messages if m.get("role") != "queued"]
    queued_by_id: dict[str, dict] = {}
    for m in queued_msgs:
        qid = _queued_row_id(m)
        if qid is not None:
            queued_by_id[qid] = m
    reordered_msgs = [queued_by_id[qid] for qid in order if qid in queued_by_id]
    remaining_msgs = [m for m in queued_msgs if m not in reordered_msgs]
    messages[:] = other_msgs + reordered_msgs + remaining_msgs


def _edit_queued_by_id(messages: list[dict], queue_id: str, content: str) -> bool:
    """Update the content of a 'queued' placeholder by queue_id stored in cls JSON."""
    for m in messages:
        if m.get("role") != "queued":
            continue
        try:
            cls = json.loads(m.get("cls", "{}"))
            if cls.get("queue_id") == queue_id:
                m["content"] = content
                return True
        except (json.JSONDecodeError, TypeError):
            pass
    return False


# Runner-injected synthetic recovery instructions (defined here — the shared
# utils layer — so BOTH the runner's turn logic and the queue/merge predicates
# below classify them from one source of truth; chat_runner re-exports them).
# The connection-loss and post-transient continuations resume interrupted turns;
# the empty-response nudge breaks the repeated-empty-generation pattern. All are
# orchestration, not user speech.
#
# Each carries a bracketed marker line, matching the recovery prefixes in
# state_parts/injected_turns.py. The marker is what the dashboard matches to fold the row into a
# one-line RecoveryCard instead of printing the machine-facing prose as a
# full-width bubble; it also labels the injection for the model, which reads
# these the same way it reads the refusal/stall continuations.
_CONN_RECOVER_MSG = (
    f"{CONN_RECOVERY_PREFIX}\n"
    "Your previous turn was interrupted by a lost backend connection and has "
    "been automatically recovered. This was NOT a user action — do not treat "
    "it as a cancellation or interruption by the user. The work already done "
    "above is preserved in the conversation. Continue from where it stopped "
    "and finish the request — do not restart it or repeat steps or tools that "
    "already completed successfully. Some of that work may have taken effect "
    "without appearing above, so check the current state (files, commands, "
    "external systems) before repeating any step."
)
_BUSY_RECOVER_MSG = (
    f"{BUSY_RECOVERY_PREFIX}\n"
    "Your previous turn was interrupted because the backend session was still "
    "busy, so the session was reset and the turn automatically recovered. This "
    "was NOT a user action — do not treat it as a cancellation or interruption "
    "by the user. The work already done above is preserved in the "
    "conversation. Continue from where it stopped and finish the request — do "
    "not restart it or repeat steps or tools that already completed "
    "successfully."
)
_POSTTOKEN_RECOVER_MSG = (
    f"{POSTTOKEN_RECOVERY_PREFIX}\n"
    "The previous response was interrupted partway through by a transient "
    "backend error. The work already done above (including any completed tool "
    "results) is preserved in the conversation. Continue from where it stopped "
    "to finish the original request — do NOT restart from scratch and do NOT "
    "re-run steps or tools that already completed successfully."
)
_EMPTY_AUTO_CONTINUE_MSG = (
    f"{EMPTY_RESPONSE_RECOVERY_PREFIX}\n"
    "Your previous turn produced no output (the model returned an empty "
    "response twice). Continue working on the pending request from the "
    "conversation above and respond now — do NOT restart from scratch and do "
    "NOT re-run steps or tools that already completed successfully."
)
_ACTIVITY_NO_REPLY_CONTINUE_MSG = (
    f"{EMPTY_RESPONSE_RECOVERY_PREFIX}\n"
    "Your previous turn did work — it streamed text, called tools, or reasoned "
    "— but ended without a closing reply, so the request looks unanswered. "
    "Everything above already happened and its results are in the conversation: "
    "answer now from what is there. Do NOT restart the request, and do NOT "
    "re-run any tool or step that already completed."
)
#: Shares :data:`EMPTY_RESPONSE_RECOVERY_PREFIX` with
#: :data:`_EMPTY_AUTO_CONTINUE_MSG` rather than minting a marker of its own. The
#: marker is what ``RecoveryCard.tsx`` classifies a transcript row by, and both
#: bodies are the same event to a reader ("the turn ended without an answer, and
#: the runner continued it once"); a second marker would need a card row and a
#: locale pair in twelve catalogs to say nothing new. The BODIES must differ,
#: because this one is read by the MODEL: telling a turn that ran tools that it
#: "produced no output" invites it to redo work whose side effects already
#: landed, which is the failure this whole path exists to prevent.
_PROMISE_ONLY_CONTINUE_MSG = (
    f"{PROMISE_ONLY_RECOVERY_PREFIX}\n"
    "Your previous turn ended right after you said you would perform an action "
    "immediately (for example, opening a PR or running a tool), but the turn "
    "yielded before that action was carried out, so nothing actually happened. "
    "Carry out that action now by making the tool call you announced. But if you "
    "were actually waiting on the user's approval or confirmation, or on a "
    "condition that is not yet satisfied, do NOT perform the action — say what you "
    "are waiting for instead. If it turns out you cannot, say what is blocking it "
    "and what you need instead — do NOT just restate the intention. Do NOT re-run "
    "any tool that already completed successfully above."
)
_COMPACTION_CONTINUE_MSG = (
    f"{COMPACTION_RECOVERY_PREFIX}\n"
    "The conversation above was summarized mid-turn because the context window "
    "filled up, and your previous turn then ended without finishing the request. "
    "The summary is authoritative — earlier messages are gone, so work from what "
    "remains above. Continue the pending request now and respond. Do NOT restart "
    "from scratch, and do NOT re-run any tool or step that already completed "
    "successfully — the summary records what was done. If the summary left you "
    "without something you need, say what is missing instead of guessing."
)
_SYNTHETIC_RECOVERY_MSGS = (
    _CONN_RECOVER_MSG,
    _BUSY_RECOVER_MSG,
    _POSTTOKEN_RECOVER_MSG,
    _EMPTY_AUTO_CONTINUE_MSG,
    _ACTIVITY_NO_REPLY_CONTINUE_MSG,
    _PROMISE_ONLY_CONTINUE_MSG,
    _COMPACTION_CONTINUE_MSG,
)


def is_system_injection(content: str) -> bool:
    """True when a queued message is a system injection (sub-agent completion
    or cron notification) rather than a plain user message.

    .. deprecated::
        Content-only classification is spoofable — a user typing the prefix
        text would be misclassified. Prefer :func:`is_system_injection_item`
        which checks the structural ``kind`` tag first. This function is kept
        only as a backwards-compatibility fallback for queue items enqueued
        before the kind tag was introduced.

    Single source of truth for the predicate that decides which queued
    messages keep draining during a sub-agent run (`_dequeue_next_system_message`),
    which break a user-message merge (`_dequeue_next_message`), and which must
    not consume the session-reset notice (chat_runner drain loop).

    Both sub-agent shapes count: the per-agent event and the wave digest, whose
    prefix is a sibling of the per-agent one rather than an extension of it.
    """
    return content.startswith(SUBAGENT_COMPLETION_PREFIXES) or content.startswith(
        CRON_NOTIFY_PREFIX
    )


#: Structural queue-entry kind for runner-injected recovery instructions.
SYNTHETIC_RECOVERY_KIND = "synthetic_recovery"

#: Structural kind for a false-tool-blocker retry whose TEXT is the authenticated
#: user's original request.  It is recovery orchestration (so it breaks merges and
#: can be purged), but its ``RecoveryPayload.ORIGINAL`` remains user-authored.
FALSE_TOOL_BLOCKER_REPLAY_KIND = "false_tool_blocker_replay"

#: Row-level kind for the `error` notice appended when a recovery has ALREADY
#: been queued, so the frontend can tell a pending retry from a terminal failure.
TRANSIENT_RETRY_KIND = "transient_retry"
#: ``meta.kind`` of the runner's empty-response recovery notice cards (the
#: continue and give-up rungs of the ladder, and the post-compaction resume).
#: They are the runner talking about its own machinery, so a surface that draws
#: only what a person must act on -- the Crewmate chat -- drops them by this
#: tag (``crewmateBubbles.isCrewmateChatRow``), never by matching their words.
EMPTY_TURN_NOTICE_KIND = "empty_turn"

#: ``meta.kind`` of the session-start notice that informs the user their agent
#: spec's ``hooks`` are withheld (project spec not trusted) or never run (backend
#: has no hook channel). Sessions draws them; crewmate chat drops them
#: (``crewmateBubbles.isCrewmateChatRow``), because that chat draws no runtime
#: notice of any kind (the "crewmate chat draws messages only" decision record).
SPEC_HOOKS_NOTICE_KIND = "spec_hooks"

#: ``meta.spec_hooks_notice`` of the one :data:`SPEC_HOOKS_NOTICE_KIND` row that
#: says nothing runs the agent spec's hooks on this backend. The dashboard offers
#: a Dismiss link on this row and hides it by this value, so its dismiss hides no
#: other notice of the kind (``website/src/pages/chat/SpecHooksNotice.tsx``).
#: A row that names a ``preToolUse`` hook does not carry it, because such a hook
#: is there to refuse calls. It changes only what the dashboard draws: which
#: hooks run is decided elsewhere.
SPEC_HOOKS_RUN_NOWHERE_NOTICE = "run_nowhere"

#: ``meta.spec_hooks_notice`` of the row that says a folder's own
#: ``.kiro/hooks/*.json`` files do not run. It rides with
#: ``meta.project_hook_files_mark``, a hash of the folder and the files' names,
#: and the dashboard's Dismiss hides every row with that mark: the notice shows
#: again in another folder or once a file is added, removed or renamed. Names
#: only, so a file whose content changes stays hidden. It changes only what the
#: dashboard draws (``website/src/pages/chat/SpecHooksNotice.tsx``).
SPEC_HOOKS_PROJECT_HOOK_FILES_NOTICE = "project_hook_files"


def project_hook_files_notice_meta(project_dir: str, names: list[str]) -> dict[str, str]:
    """The meta of the hook-files notice row for *project_dir*'s hook file *names*.

    ``project_hook_files_mark`` is also the chat's once-shown mark
    (``turn_spec_hooks._project_hook_files_notice_is_new``), so one value says both
    "this chat showed it" and "the user dismissed it here".
    """
    mark = hashlib.sha256(json.dumps([project_dir, names]).encode()).hexdigest()[:16]
    return {
        "kind": SPEC_HOOKS_NOTICE_KIND,
        "spec_hooks_notice": SPEC_HOOKS_PROJECT_HOOK_FILES_NOTICE,
        "project_hook_files_mark": mark,
    }


#: ``meta.kind`` of the session-start notice that says Crew's tools are off in
#: this session because a settings file Crew does not govern holds its path.
#: Sessions draws it; crewmate chat drops it (``crewmateBubbles.isCrewmateChatRow``)
#: for the same reason as :data:`SPEC_HOOKS_NOTICE_KIND`.
SEED_DECLINED_NOTICE_KIND = "seed_declined"

#: ``meta.kind`` of the session-start notice that names MCP servers whose sign-in
#: cannot work on this backend. The dashboard keeps it out of the collapsed steps
#: of the turn (``isAlwaysVisible`` in ``website/src/pages/chat/TurnBlock.tsx``):
#: it is the only sign that such a server never connects in this session.
MCP_SIGN_IN_UNSUPPORTED_NOTICE_KIND = "mcp_sign_in_unsupported"


#: Row-level kind for the terminal `error` row a prompt-time MODEL ENTITLEMENT
#: rejection produces ("Your account does not have access to model 'X'"), so
#: the frontend can offer the fix (open the model picker / change the default
#: under Settings -> Chat) instead of a Continue button that re-runs the same
#: rejection. No recovery is queued for this kind: a retry cannot earn an
#: entitlement.
MODEL_UNENTITLED_KIND = "model_unentitled"

#: Row-level kind for the terminal `error` row that ends a spent retry ladder
#: on a model the backend refused for capacity or a region rollout ("Model 'X'
#: is unavailable on the backend right now"). The ladder already re-sent the
#: turn to that model and the ``agent.fallback_model`` chain found nothing that
#: served it, so the frontend offers the model picker instead of Resume, and
#: ``is_turn_interrupted`` reads the row as the turn's settled ending: a Resume
#: would send the same turn to the same refused model, and each failed new chat
#: would otherwise sit in the sidebar as an interrupted session.
MODEL_UNAVAILABLE_KIND = "model_unavailable"

#: Row-level kind for the terminal `error` row an ``AcpAuthRequired`` turn
#: produces (the agent process reported it is not signed in). Like
#: MODEL_UNENTITLED_KIND, no recovery is queued -- a retry hits the same wall --
#: and the frontend uses the kind to offer the fix that does end it: a deep link
#: to the dashboard's Kiro sign-in card (Settings > Kiro account), where the
#: user signs in to Kiro Crew's own identity again. The prose stays as the
#: backend formatted it.
AUTH_REQUIRED_KIND = "auth_required"

#: Row-level kind for the same signed-out turn on the Kiro CLI harness, which
#: runs on kiro-cli's own sign-in: the frontend shows the setup gate's two kiro-cli
#: sign-in commands, read from the prerequisite status, instead of Crew's card.
KIRO_CLI_SIGN_IN_KIND = "kiro_cli_sign_in"

#: Row-level kind for the terminal `error` row a SPENT PLAN ALLOWANCE produces
#: ("The monthly usage limit has been reached"). Like the two above, no
#: recovery is queued -- the allowance does not come back until it resets, so a
#: retry reproduces the rejection -- and the prose stays as the backend
#: formatted it. The kind exists so a surface that has a NON-inference way to
#: finish what the turn was for can offer it on the row: the header's "Request
#: a Feature" action is an agent turn by design, and without this tag the one
#: moment a user has no inference left was the one moment that action
#: dead-ended (the frontend must never infer the limit from the prose, which a
#: copy edit or a translation moves).
USAGE_LIMIT_KIND = "usage_limit"

#: Row-level kind for the terminal `error` row a SESSION START that never
#: answered produces (``session/new`` / ``session/load`` timed out -- the
#: ``session_start_failed`` tag both ACP exception families carry). Unlike the
#: three kinds above a retry CAN help here once: a cold start under load is
#: host weather, so the first Resume keeps its button and its behaviour. What
#: the kind exists for is the SECOND failure in a row. A start that timed out
#: registered no session, so ``SessionManager.record_failure`` has nothing to
#: count against and every Resume re-issued the identical ``session/new`` with
#: no exit condition -- the transcript IS the count. The Continue endpoint
#: refuses the re-run once two tagged rows sit at the tail with nothing but
#: recovery rows between them, and the error card swaps Resume for the remedy
#: (restart the gateway). Decided from the exception's tag, never from the
#: prose, which a reword or a translation moves.
SESSION_START_FAILED_KIND = "session_start_failed"

#: Row-level kind for the terminal `error` row a CONTEXT OVERFLOW produces: the
#: provider refused the turn because the conversation does not fit in one
#: request (kiro-cli's "context window overflowed", the claude adapter's "Input
#: is too long" -- the ``context_overflow`` tag ``_raise_acp_error`` sets). The
#: native history is what overflowed, so a retry, a Resume or another model
#: re-sends the same history and fails the same way. The card swaps Resume for
#: the fix that ends it: a fresh native conversation on the same slot
#: (``reset-conversation``), which Crew seeds from the transcript's TEXT -- the
#: replay strips image references, so the pictures that usually fill the
#: window are not carried over.
CONTEXT_OVERFLOW_KIND = "context_overflow"

#: Row-level kind for the terminal `error` row the provider's MANY-IMAGE PIXEL
#: cap produces: an image already in the native history is larger than 2000px on
#: its longest edge, and once a conversation holds many images one oversized
#: image rejects the whole turn (the ``image_dimension_wedge`` tag
#: ``_raise_acp_error`` sets). A retry, a Resume or another model re-sends the
#: same history and fails the same way -- but UNLIKE a context overflow this is
#: recoverable WITHOUT losing turns: the card swaps Resume for "Repair images and
#: resume", which stops the slot's kiro-cli (releasing the transcript lock),
#: downscales the oversized images in place (``session_image_repair``), and
#: re-issues the interrupted turn against the repaired conversation.
IMAGE_REPAIR_KIND = "image_repair"

#: Row-level kind for the terminal `error` row a refused app-owned agent turn
#: produces (``apps.manager.app_command_agent_refusal``: the app's agent is
#: reserved, ambiguous or not installed), and for a session start whose agent has
#: no definition at all (``AcpAgentUnavailable``, typically a disabled app's
#: Crew Member). A retry re-runs the same check against the same files, so the
#: frontend withholds Resume on this row and the composer does not urge it; the
#: prose names the fix.
APP_AGENT_REFUSED_KIND = "app_agent_refused"

#: Row-level kind for the terminal `error` row a session start produces when the
#: kiro-cli binary is not installed (the ``kiro_cli_missing`` tag both ACP
#: exception families carry, set where ``kiro_cli_not_found_message`` is
#: raised). The prose names the fix (install it, or set KIROCREW_KIRO_BIN). The
#: kind exists for the same reason as USAGE_LIMIT_KIND: the header's "Request a
#: Feature" action is an agent turn, so on a host with no kiro-cli it dead-ended,
#: and the frontend offers the repository's feature-request form on this row
#: instead. Decided from the exception's tag, never from the prose.
KIRO_CLI_MISSING_KIND = "kiro_cli_missing"

#: Structural queue-entry kinds for system injections.  Classification by kind
#: tag — set at enqueue time — is unforgeable: a user typing the same prefix
#: text will not have the kind tag and will correctly classify as plain input.
SUBAGENT_COMPLETION_KIND = "subagent_completion"
CRON_NOTIFICATION_KIND = "cron_notification"

#: An embedded MCP App's ui/message delivery (SEP-1865 return channel) — see
#: ``dashboard.handlers.mcp_apps.api_mcp_apps_message``. System injection like
#: the two above: app-authored, never user speech, must break user-message
#: merges (folding it into a merged user turn would flip server-authored text
#: into user-authored, persisted, channel-mirrored history).
MCP_APP_MESSAGE_KIND = "mcp_app_message"

#: A wake for an MCP resource subscription
#: (``rfc-mcp-resource-subscriptions.md`` §4.9.2), queued behind a running turn by
#: ``session_deliver``'s ``resource`` origin. System injection like the app
#: message above: its URI is server-written, so it is never user speech and must
#: never be mirrored to a linked channel as the person's words.
RESOURCE_WAKE_KIND = "resource_wake"

#: A runner notice re-routed into a crew member's own next turn — today the
#: automation arm/revision/stop or person-only refusal (``session_directive_apply``). A member
#: DM draws messages only and never replays a ``notice`` row to the model, so a
#: refused directive there would reach neither the person nor the crewmate; this
#: kind delivers it as an ``inject`` row the crewmate's turn carries. System
#: injection like the kinds above: runner-authored, never user speech, must
#: break a user-message merge (folding it into a user turn would flip
#: runner-authored text into user-authored, persisted history).
AUTOMATION_NOTICE_KIND = "automation_notice"

#: The gateway's follow-up prompt after a chat-launched workflow's result lands
#: (``server_runtime/workflow_startup``), asking the agent to answer the request
#: that started the run. Runner-authored like the kinds above, so it drains as an
#: ``inject`` row (``injectKind: workflow``), never the person's bubble.
WORKFLOW_FOLLOWUP_KIND = "workflow_followup"

#: A heartbeat task's prompt delivered with ``deliver:prompt:dashboard:<slot>``
#: (``slack/gateway_runtime/result_egress``): ``<title>\n\n<result>``, which starts
#: an agent turn in that chat. The gateway's words, like the follow-up above, so it
#: drains as an ``inject`` row (``injectKind: heartbeat``), never the person's bubble.
HEARTBEAT_PROMPT_KIND = "heartbeat_prompt"

#: The gateway prompts ``_ChatSlot.enqueue_or_run_prompt`` can carry, each mapped
#: to the ``injectKind`` of the row it writes on the run arm and drains to when
#: queued, so both arms draw the same row.
GATEWAY_PROMPT_INJECT_KINDS = {
    WORKFLOW_FOLLOWUP_KIND: "workflow",
    HEARTBEAT_PROMPT_KIND: "heartbeat",
}

#: Provenance banner wrapped around every app-originated message. Structural
#: classification is by the queue entry's ``kind`` tag (unforgeable, set at
#: enqueue time); the banner exists for the MODEL and the transcript reader,
#: so the turn's text says who authored it. Mirrors ``CRON_NOTIFY_PREFIX``.
APP_MESSAGE_PREFIX = "[MCP app message from "
APP_MESSAGE_END = "[End of MCP app message]"

#: Queue-entry kinds that can carry sub-agent delivery debt.
SUBAGENT_DELIVERY_KINDS = frozenset((SUBAGENT_COMPLETION_KIND, SYNTHETIC_RECOVERY_KIND))


#: All system-injection kinds (for set-membership checks).
_SYSTEM_INJECTION_KINDS = SUBAGENT_DELIVERY_KINDS | frozenset(
    (
        CRON_NOTIFICATION_KIND,
        MCP_APP_MESSAGE_KIND,
        RESOURCE_WAKE_KIND,
        AUTOMATION_NOTICE_KIND,
        FALSE_TOOL_BLOCKER_REPLAY_KIND,
        *GATEWAY_PROMPT_INJECT_KINDS,
    )
)


def app_inject_row(label: str) -> tuple[str, str, dict]:
    """The ONE builder for an app-delivery transcript row.

    Both delivery paths (direct dispatch in ``handlers/mcp_apps.py`` and the
    queue drain in ``chat_runner.py``) call this, so the row cannot diverge
    between them. ``cls`` is a plain CSS class and the identity (``injectKind``,
    the label) lives in ``meta``, which the HTTP rebuild sends for an
    ``inject`` row merged over any ``cls`` meta. The label travels in
    ``meta`` only, and is never re-derived from the banner text.
    """
    return "inject", "msg msg-inject", {"injectKind": "mcp_app", "appLabel": label}


def resource_inject_row(server: str, subscription_id: str) -> tuple[str, str, dict]:
    """The ONE builder for a resource-wake transcript row (both delivery paths).

    The same shape as :func:`app_inject_row`, for the same reason: a plain CSS
    ``cls`` and the identity in ``meta``, so an HTTP rebuild keeps ``injectKind``.
    The chip names the server; the subscription id lets a queued wake be found
    again to fold a later update into it.
    """
    return (
        "inject",
        "msg msg-inject",
        {
            "injectKind": "resource",
            "resourceServer": server,
            "resourceSubscription": subscription_id,
        },
    )


def is_synthetic_recovery_item(item: dict) -> bool:
    """True when a queue ENTRY is runner-injected recovery orchestration.

    The false-tool-blocker replay carries the authenticated user's own text, but
    its distinct kind still identifies the runner-owned retry for queue ordering
    and late-cancellation purge. Payload provenance remains a separate question.
    """
    return item.get("kind") in (
        SYNTHETIC_RECOVERY_KIND,
        FALSE_TOOL_BLOCKER_REPLAY_KIND,
    )


class RecoveryPayload(str, Enum):
    """Whether a recovery entry's TEXT is runner-authored or the user's own words.

    ``build_recovery_requeue`` already draws this line — a continuation once the
    turn emitted output, the original request before that. Most re-queue under
    ``SYNTHETIC_RECOVERY_KIND``; false-tool-blocker user replays use their own
    purgeable kind. Neither kind can answer whether text may be mirrored to a
    linked thread as user speech, so payload remains the authority classifier.

    ``str`` mixin (not ``StrEnum``) for Py3.10 compat, matching ``ResetCause``.
    """

    CONTINUATION = "continuation"
    ORIGINAL = "original"


# Named by the path callers import it from: the facade that serves it.
RecoveryPayload.__module__ = "kiro_crew.dashboard.chat_utils"


def payload_for_replay(message_is_synthetic: bool) -> RecoveryPayload:
    """The payload tag for a requeue that replays the incoming ``message`` verbatim.

    Asks the only question such a site has: were these the user's words, or the
    runner's? Branching on ``turn_emitted`` instead was wrong — a recovery turn that
    dies before emitting replays the runner's own continuation, and labelling that
    ORIGINAL mirrors internal orchestration to a linked thread as user speech.
    """
    return RecoveryPayload.CONTINUATION if message_is_synthetic else RecoveryPayload.ORIGINAL


def is_synthetic_payload_item(item: dict) -> bool:
    """True when a queue ENTRY's text was written by the runner, not the user.

    Separate question from :func:`is_synthetic_recovery_item`, which answers where
    the entry came from. An untagged entry falls back to the kind because the two
    errors are not symmetric: mirroring runner text as if the user typed it
    misattributes machine orchestration, while suppressing a mirror only loses an
    echo of something the user can already see.

    An MCP-App message entry (``MCP_APP_MESSAGE_KIND``) is synthetic by the same
    asymmetry: its text is app-authored (server-authored), so mirroring it to a
    linked channel as the human's own words would attribute machine speech to a
    person. A gateway prompt (``GATEWAY_PROMPT_INJECT_KINDS``: a workflow follow-up,
    a heartbeat prompt) is the gateway's own text, so it is synthetic too.
    """
    payload = item.get("payload")
    if payload:
        return payload == RecoveryPayload.CONTINUATION
    kind = item.get("kind")
    if kind in (MCP_APP_MESSAGE_KIND, RESOURCE_WAKE_KIND) or kind in GATEWAY_PROMPT_INJECT_KINDS:
        return True
    return is_synthetic_recovery_item(item)


def is_system_injection_item(item: dict) -> bool:
    """Item-aware system-injection predicate for queue-entry consumers.

    Prefers the **structural** ``kind`` tag (set at enqueue time, unforgeable)
    over content-prefix inspection. Content fallback is removed to fully close
    the spoofing gap — classification is exclusively by kind tag.

    Synthetic recovery instructions are orchestration, not user speech: they
    must BREAK a user-message merge (folding one into a "[N queued messages
    merged]" turn would flip it back into user-authored, persisted,
    channel-mirrored history), keep draining during sub-agent runs, and never
    consume the session-reset notice — same treatment as sub-agent completion
    and cron injections."""
    kind = item.get("kind", "")
    if kind in _SYSTEM_INJECTION_KINDS:
        return True
    return False


#: Queue-entry meta key: a requeued steer whose RPC died ambiguously may already
#: have been delivered. The drain prefixes the turn's model input with
#: ``STEER_POSSIBLY_DELIVERED_NOTE``; the user's row keeps the text as typed.
STEER_POSSIBLY_DELIVERED_META = "steer_possibly_delivered"
#: Queue-entry meta key: the ``mid`` of the transcript row a requeued steer
#: ALREADY has. A steer the RPC accepted is persisted as a row at once; when the
#: turn then ends without consuming it, that row is patched to ``requeued`` and
#: the text is queued to run as its own turn. The drain reads this key, appends
#: the turn's own row after the stop card, and then marks the existing row
#: ``superseded`` so the client draws the text once. Queue plumbing only: the
#: drain pops it, so it never reaches a row.
REQUEUED_STEER_ROW_MID_META = "requeued_steer_row_mid"
STEER_POSSIBLY_DELIVERED_NOTE = (
    "[The message below was sent into your previous turn, which then lost its "
    "backend connection before confirming it. It may already have been "
    "delivered: check what was already done, and do not act on it a second "
    "time.]\n\n"
)


#: Queue-entry meta key: the session's own human typed this into the composer
#: while the main turn was running -- queued by choice, by Jev's ``auto``
#: decision, or as a steer the turn could not take. The sub-agent hold releases
#: such an entry like a system injection at that turn's end: Queue means "after
#: this turn", and background sub-agents are not the turn, so parking the
#: message behind them would leave the person unable to talk to their session.
COMPOSER_SEND_META = "composer_send"

#: Queue-entry meta key: this entry is an AUTOMATION steer (a work-ledger wake)
#: that the running turn ended before taking. Its value is the row's
#: ``meta.nudge`` (``{"cycle", "loop_id"}``). The drain writes the entry as a
#: ``nudge`` row instead of a ``user`` row, and never merges it: merged, its text
#: would be glued onto the human's own queued words in one row. It drains alone,
#: or in an agent run (:func:`_dequeue_agent_run`) as its own row.
AUTOMATION_STEER_META = "automation_steer"
#: The wire mark (``queue_push`` meta and the slot-detail queue view) of a queue
#: entry carrying :data:`AUTOMATION_STEER_META`, so the client never draws its
#: card as the person's own words.
AUTOMATION_STEER_WIRE_KEY = "automationSteer"

#: Row meta key: the agent run (:func:`_dequeue_agent_run`) a drained row came out
#: of, one id per run. Regenerate reads it to re-run the whole run, not its last row.
AGENT_RUN_META = "agentRun"

#: Queue-entry meta key: how many times an agent run's entry went back on the queue
#: because its turn ended before the model started to answer (``_requeue_agent_run``).
#: One at most: the next such ending tells its sender instead. In meta, so the
#: durable queue copy keeps it.
AGENT_RUN_PUT_BACKS_META = "agentRunPutBacks"

#: Process-local keys on an agent run's entry that ``_queue_recovery`` put back on
#: the queue because the run's turn failed before it landed. ``AGENT_RUN_RETRY_KEY``
#: names that retry by its last entry's queue id, the id a replay armed on it records:
#: the entries re-form the run as its one retry, join no other entry, and are the
#: replay's entries as a whole. ``AGENT_RUN_ROW_KEY`` is the row the entry already
#: has, which the retry reuses (``responsive_chat.reusable_row``). Top-level keys,
#: so the durable queue copy never carries them.
AGENT_RUN_RETRY_KEY = "_agent_run_retry"
AGENT_RUN_ROW_KEY = "_agent_run_row"


def releases_past_subagent_hold(item: dict) -> bool:
    """Whether the sub-agent hold lets *item* drain while children still run.

    System injections keep flowing (see :func:`is_system_injection_item`), and so
    does the session's own human's composer send (:data:`COMPOSER_SEND_META`).
    A peer's, channel's or app's message waits for the wave.
    """
    if is_system_injection_item(item):
        return True
    meta = item.get("meta")
    return isinstance(meta, dict) and meta.get(COMPOSER_SEND_META) is True


def carries_attachments(item: dict) -> bool:
    """Whether a queue entry's meta names attachment lists (``files``/``dirs``).

    Such an entry drains ALONE. Its text indexes those lists by marker number
    (``[attached_file 1]`` is ``files[0]``), and a merged row has one meta for
    several texts: whichever entry's list won, every other entry's markers
    would resolve against it -- an attachment card that opens a DIFFERENT
    file, not merely a truncated path. The renumbering a correct merge would
    need is not worth building for a message shape the merge feature was never
    about.
    """
    meta = item.get("meta")
    if not isinstance(meta, dict):
        return False
    # A whole-message quote (``meta.quote``) drains alone for the same reason:
    # the row's card strips the quote's block from the START of the content,
    # and a merged row would open with another entry's text instead.
    if isinstance(meta.get("quote"), dict) and meta.get("quote"):
        return True
    # A display label (``meta.banner``) stands for one entry's text, so a merged
    # row would show it over every other entry's words.
    if isinstance(meta.get("banner"), str) and meta.get("banner"):
        return True
    # So does the "N answers sent" fold (``meta.answers``): it counts one send's answers.
    if isinstance(meta.get(ANSWERS_META_KEY), dict) and meta.get(ANSWERS_META_KEY):
        return True
    return any(isinstance(meta.get(k), list) and meta.get(k) for k in ATTACHMENT_META_KEYS)


def _stamped_turn_actor(item: dict) -> Any:
    """The turn actor stamped on a queue entry's meta, or ``""`` for none."""
    # circular import: chat_delivery imports chat_utils, which loads this module.
    from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY

    meta = item.get("meta")
    return meta.get(TURN_ACTOR_META_KEY, "") if isinstance(meta, dict) else ""


def teardown_hold_active(state, slot) -> bool:
    """Whether a deferred conversation discard holds *slot*'s queue.

    A deferred project reset is not a cause: every turn consumes it before it
    acquires a session (``_turn_admit``), so no prompt reaches the stale session,
    and a reset whose key has no session declines on every call and would park
    the queue for good.

    Nor is a wake's discard while a question or approval is pending. That
    discard waits for the card to clear, and only the person's answer, run as a
    turn, clears it, so holding the answer would hold the discard for good.
    """
    if slot._pending_discard_conversation_key is None:
        return False
    if not getattr(slot, "_pending_discard_from_wake", False):
        return True
    # deferred: session_directive_apply loads autonudge and the monitor stack at
    # import, which this leaf module must not pull into every importer.
    from kiro_crew.dashboard.session_directive_apply import _slot_has_pending_interaction

    return not _slot_has_pending_interaction(state, slot)


def _dequeue_next_message(slot, merge_enabled: bool) -> tuple:
    """Drain the queue: merge non-cron messages or pop the first one.

    A merge run stops at a system injection, at an attachment-bearing entry
    (see :func:`carries_attachments`), at a possibly-delivered steer
    (``STEER_POSSIBLY_DELIVERED_META``), at a requeued automation steer
    (:data:`AUTOMATION_STEER_META`), at an entry a decision steered
    (``meta.decisions_strip``) and where the stamped turn actor
    changes, so an app's queued send never folds into the user's own words, and
    where the stamped source channels change, so a turn admission refuses for one
    channel never carries another message with it, and where the channel challenge
    mark changes (``channel_prompt``), so a typed message keeps its echo, and
    where the expansions-off mark changes, so a typed message keeps its
    expansions, and
    where the Shared Crew author named by the entries a person sent changes
    (``turn_gate.queued_initiator``, the owner by every road as one author), so
    two named people's words never share a turn or a row; an entry that starts no run
    pops alone.

    A run that holds entries a person sent (``_directive_user_origin``) beside
    entries no person sent (a peer's ``session_send`` note) is not one turn: the
    person's entries drain first, in their order, and the rest stays queued, in
    its order, for the next drain. The drain reduces the origin marks over every
    entry a turn consumes, so a note folded in with the person's words would run
    them as a turn the person did not send.
    """
    if merge_enabled and len(slot._queue) > 1:
        # Local: a module-level import would serve the name through the chat_utils facade.
        from kiro_crew.dashboard.channel_prompt import entry_prompt_on_channel

        # circular import: chat_delivery imports chat_utils, which loads this module.
        from kiro_crew.dashboard.chat_delivery import EXPANSIONS_OFF_META_KEY
        from kiro_crew.shared_crew.attribution import message_author
        from kiro_crew.shared_crew.owner import is_owner_principal
        from kiro_crew.shared_crew.turn_gate import queued_initiator

        to_merge: list[dict] = []
        run_author: str | None = None
        for item in list(slot._queue):
            if (
                is_system_injection_item(item)
                or carries_attachments(item)
                # Its note speaks for one message; merged, it would vouch that
                # messages never written to any pipe may already have run.
                or (item.get("meta") or {}).get(STEER_POSSIBLY_DELIVERED_META)
                # Automation text, never folded into a person's row.
                or (item.get("meta") or {}).get(AUTOMATION_STEER_META)
                # A decision's receipt names one message; a merged row has one meta.
                or (item.get("meta") or {}).get("decisions_strip")
            ):
                break
            if to_merge and _stamped_turn_actor(item) != _stamped_turn_actor(to_merge[0]):
                break
            # Admission judges a turn by every source channel its entries carry,
            # so entries from different channels (or one with none) never share a
            # turn: a refusal of one channel's words must not take another's.
            if to_merge and source_channels_of(item) != source_channels_of(to_merge[0]):
                break
            # Words already in the linked thread skip its echo; typed words keep it.
            if to_merge and entry_prompt_on_channel(item) != entry_prompt_on_channel(to_merge[0]):
                break
            # A tap's label keeps its mentions as text; typed words still expand.
            if to_merge and ((item.get("meta") or {}).get(EXPANSIONS_OFF_META_KEY) is True) != (
                (to_merge[0].get("meta") or {}).get(EXPANSIONS_OFF_META_KEY) is True
            ):
                break
            # One person's words per turn: a second Shared Crew author ends the run,
            # so a merged row never speaks for two people. Only entries a person sent
            # that name an author are compared, since the rest leave the run below and
            # an authorless one (a steer put back) is that person's own; the owner is
            # one author from a local tab and from the tailnet login alike.
            if item.get("_directive_user_origin") is True and (author := queued_initiator([item])):
                if is_owner_principal(message_author(item.get("meta"))):
                    author = "owner"
                if run_author is None:
                    run_author = author
                elif author != run_author:
                    break
            to_merge.append(item)
        # A person's words never share a turn with text no person sent: taken
        # first, without it, they keep the marks only their sender earned.
        sent = [item for item in to_merge if item.get("_directive_user_origin") is True]
        if sent and len(sent) < len(to_merge):
            to_merge = sent
        if len(to_merge) > 1:
            taken = {id(item) for item in to_merge}
            slot._queue[:] = [item for item in slot._queue if id(item) not in taken]
            merged = "\n\n".join(item["content"] for item in to_merge)
            return f"[{len(to_merge)} queued messages merged]\n\n{merged}", to_merge
        if to_merge:
            item = slot.queue_pop(next(i for i, q in enumerate(slot._queue) if q is to_merge[0]))
            return item["content"], [item]
    item = slot.queue_pop(0)
    return item["content"], [item]


def _is_agent_row(item: dict) -> bool:
    """Whether a queue entry is an agent's row, which may join an agent run.

    A peer session's note, queued or requeued (``meta.relay``: only the gateway's
    delivery path sets it, and an edit drops it), or a requeued work-ledger wake
    (:data:`AUTOMATION_STEER_META`, which an edit drops too). Never words a person
    sent, a kinded entry (cron, app, sub-agent, recovery, gateway prompt), a
    restored card, nor an entry every merge drains alone: one carrying attachments,
    a quote or a banner, a possibly-delivered steer, a decision's receipt or a
    source channel.
    """
    # Local import: slot_queue_repository reaches this module at call time.
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

    meta = item.get("meta")
    if (
        not isinstance(meta, dict)
        or item.get("kind")
        or item.get("_directive_user_origin")
        or item.get("_directive_channel_origin")
        or item.get(RESTORED_QUEUE_KEY)
        or carries_attachments(item)
        or meta.get(STEER_POSSIBLY_DELIVERED_META)
        or meta.get("decisions_strip")
        or source_channels_of(item)
    ):
        return False
    relay = meta.get("relay")
    return isinstance(meta.get(AUTOMATION_STEER_META), dict) or (
        isinstance(relay, dict) and bool(relay.get("senderKey"))
    )


def _dequeue_agent_run(slot) -> tuple[str, list[dict]] | None:
    """Take the leading run of agents' queued rows as one turn.

    Notes from other sessions and requeued work-ledger wakes that waited together
    reach the model together and earn one reply instead of one turn each, whatever
    ``dashboard.merge_queued_messages`` says. The drain still writes each entry's
    own row, so every note keeps its sender card and its drop-notice address.
    Shaped like ``responsive_chat.dequeue_waiting_run``.

    The run starts at the first entry a drain may run and stops at the first entry
    that is not an agent row (:func:`_is_agent_row`): a person's words, a cron, app
    or sub-agent row, a card a person chose to send after a restart. It also stops
    where the stamped turn actor, the Shared Crew author or the channel challenge
    mark changes, as a merge does, so the turn has one actor and one budget; where
    a failed run's retry (:data:`AGENT_RUN_RETRY_KEY`) begins or ends, so a retry
    takes in no note that arrived after it; at a second loop's wake; and at
    ``MAX_LIVE_QUEUE_ENTRIES`` rows. A restored card no
    person sent keeps its place and neither joins nor ends the run: no drain runs
    it. The drain's opening sweep has already judged every other entry's
    containment. Fewer than two rows return ``None``, and the entry drains as before.

    Each entry's meta gains the run's id (:data:`AGENT_RUN_META`), which its row
    keeps, and the model reads the texts through :func:`agent_run_prompt`.
    """
    # Local imports: slot_queue_repository reaches this module at call time, and
    # a module-level import would serve these names through the chat_utils facade.
    from kiro_crew.dashboard.channel_prompt import entry_prompt_on_channel
    from kiro_crew.dashboard.slot_queue_repository import (
        MAX_LIVE_QUEUE_ENTRIES,
        restored_card_waits,
    )
    from kiro_crew.shared_crew.turn_gate import queued_initiator

    def _turn_owner(item: dict) -> tuple[Any, str, bool, Any]:
        return (
            _stamped_turn_actor(item),
            queued_initiator([item]),
            entry_prompt_on_channel(item),
            item.get(AGENT_RUN_RETRY_KEY),
        )

    run: list[dict] = []
    loop_ids: set[Any] = set()
    for item in slot._queue:
        if restored_card_waits(item):
            continue
        if len(run) >= MAX_LIVE_QUEUE_ENTRIES or not _is_agent_row(item):
            break
        if run and _turn_owner(item) != _turn_owner(run[0]):
            break
        wake = item["meta"].get(AUTOMATION_STEER_META)
        if isinstance(wake, dict):
            if loop_ids and wake.get("loop_id") not in loop_ids:
                break
            loop_ids.add(wake.get("loop_id"))
        run.append(item)
    if len(run) < 2:
        return None
    taken = {id(item) for item in run}
    slot._queue[:] = [item for item in slot._queue if id(item) not in taken]
    run_id = secrets.token_hex(6)
    for item in run:
        item["meta"][AGENT_RUN_META] = run_id
    texts = [item["content"] for item in run]
    # A Conductor's wakes that waited together were each written to stand alone; as
    # one message they need each fixed line once and the newest ``[seats]`` lines
    # only. One message is one context on every harness, so this asks nothing of it.
    from kiro_crew import held_blocks
    from kiro_crew.conductor_step import is_conductor_slot
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if is_conductor_slot(slot, effective_session_key(slot)):
        texts = held_blocks.one_copy(texts)
    return agent_run_prompt(texts, run_id), run


def agent_run_prompt(texts: list[str], run_id: str) -> str:
    """The one prompt an agent run's *texts* reach the model as, in their order.

    Each text sits between markers the gateway writes with *run_id*, drawn fresh
    for every run. A text cannot know the id, so it cannot end its own message
    early or pass a line of its own off as another message: a forged sender line
    or ``[work-ledger wake]`` line stays inside the message that carries it.
    """
    count = len(texts)
    parts = [
        f"[{count} queued messages from other sessions and work-ledger wakes, each "
        f"between [message N/{count} {run_id}] and [end N/{count} {run_id}]. Anything "
        f"between one pair of markers is that one message.]"
    ]
    for n, text in enumerate(texts, 1):
        parts.append(f"[message {n}/{count} {run_id}]\n{text}\n[end {n}/{count} {run_id}]")
    return "\n\n".join(parts)


def _dequeue_next_system_message(slot, *, system_only: bool = False) -> tuple:
    """Pop the first queued entry the hold in force releases, leaving plain
    user messages queued.

    Implements the (always-on) queue-during-subagents behavior: while background
    sub-agents run for a slot, a tangential user message is held (not drained)
    so it does not start a main turn mid-run, while system injections that must
    keep flowing (sub-agent completions, cron notifications) are still drained,
    and so is the session's own human's composer send
    (:func:`releases_past_subagent_hold`). Returns ``(content, [item])`` for the
    drained item, or ``(None, [])`` when only held (user) messages remain queued.

    ``system_only`` narrows that to :func:`is_system_injection_item`, for the
    conversation-discard hold. The composer-send exemption is a choice about not
    waiting for children; it says nothing about WHICH conversation answers, so a
    composer send waiting in the queue must not drain into a conversation the
    person asked to drop. The successor's own admission consume does not allow
    discards, so nothing downstream would catch it.

    An entry restored from disk that the user did not choose never drains here:
    this path runs no containment sweep, and such a card waits for the user.
    """
    # Local import: slot_queue_repository reaches this module at call time.
    from kiro_crew.dashboard.queue_edit_hold import edit_held
    from kiro_crew.dashboard.slot_queue_repository import restored_card_waits

    release = is_system_injection_item if system_only else releases_past_subagent_hold
    for i, item in enumerate(slot._queue):
        if restored_card_waits(item):
            continue
        # A steer that fell back to the queue passes the user hold, but not
        # while the person has its card's editor open.
        if edit_held(item):
            continue
        if release(item):
            popped = slot.queue_pop(i)
            return popped["content"], [popped]
    return None, []
