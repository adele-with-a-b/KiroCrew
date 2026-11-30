"""ACP (Agent Client Protocol) types for kiro-cli JSON-RPC communication."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

# The steer-request readers, re-exported for existing importers.
from kiro_crew.acp.steering_wire import (  # noqa: F401
    goose_announced_run,
    goose_steer_echo_id,
    steering_advertised,
    steering_outcome,
)

# Backend identifiers, the capability sets and the selectable registry live in the
# leaf module
# ``kiro_crew.acp_backends`` (it imports nothing from this package, which is what
# lets the config loader and the dashboard read them). Re-exported here so every
# existing ``from kiro_crew.acp.types import ACP_BACKEND_*`` call site is
# unchanged — see the "ACP Backend Identifiers" section below for why they moved.
from kiro_crew.acp_backends import (  # noqa: F401 - re-exported for existing importers
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_LAUNCH,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_ACP_RUNTIME,
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_CLIENT_META_SETTINGS,
    ACP_BACKENDS_CLIENT_NEW_CONVERSATION,
    ACP_BACKENDS_COMPACT,
    ACP_BACKENDS_COMPACTION_REPORTED,
    ACP_BACKENDS_CONTEXT_RECYCLE,
    ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION,
    ACP_BACKENDS_EFFORT_OVERLAY,
    ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION,
    ACP_BACKENDS_FORK_AT_MESSAGE,
    ACP_BACKENDS_HARNESS_MANAGED_COMPACTION,
    ACP_BACKENDS_HARNESS_OWNED_SESSIONS,
    ACP_BACKENDS_HOOKS_LIST,
    ACP_BACKENDS_HOST_AUTH_CALLBACK,
    ACP_BACKENDS_INLINE_COMPACTION,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_KIRO_FAMILY,
    ACP_BACKENDS_KIRO_SLASH_COMMANDS,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_LOAD_WITHOUT_MODES,
    ACP_BACKENDS_MARKDOWN_AGENT_SPECS,
    ACP_BACKENDS_MATE_WORKER_KIT,
    ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT,
    ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
    ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD,
    ACP_BACKENDS_MCP_RELAUNCH_RELOAD,
    ACP_BACKENDS_MCP_WIRE_REINJECT,
    ACP_BACKENDS_MEMBER_CAPABILITIES,
    ACP_BACKENDS_MEMBER_DISPATCH,
    ACP_BACKENDS_MEMBER_PANEL,
    ACP_BACKENDS_MEMBER_TOOL_LIMITS,
    ACP_BACKENDS_MODEL_AT_LAUNCH,
    ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
    ACP_BACKENDS_MODEL_SELECT_UNCHECKED,
    ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION,
    ACP_BACKENDS_OPEN_EXTERNAL_URL,
    ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL,
    ACP_BACKENDS_POD_HOME_REMAP,
    ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP,
    ACP_BACKENDS_REPORT_USAGE,
    ACP_BACKENDS_RESUME_WITHOUT_LOAD,
    ACP_BACKENDS_SEED_LOCAL_SETTINGS,
    ACP_BACKENDS_SENT_IMAGE_RECORD,
    ACP_BACKENDS_SERIAL_SESSION_STARTS,
    ACP_BACKENDS_SESSION_EVICTION,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
    ACP_BACKENDS_SESSION_SHARING,
    ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE,
    ACP_BACKENDS_STEER,
    ACP_BACKENDS_STEER_CONCURRENT_PROMPT,
    ACP_BACKENDS_STEER_RETRACT,
    ACP_BACKENDS_STEERING_REQUEST,
    ACP_BACKENDS_STRUCTURED_REFUSAL,
    ACP_BACKENDS_TOOL_SEARCH_OVERLAY,
    ACP_BACKENDS_TOOL_SILENCE_TIMER,
    ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR,
    ACP_BACKENDS_UNMARKED_COMPACTION_PAIR,
    ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY,
    effort_config_option_clear_value,
    effort_config_option_id,
    effort_config_option_value,
    model_registry_namespace,
    overlay_project_scope,
    selectable_backends,
)
from kiro_crew.agent_sdk.backends import (  # noqa: F401 - re-exported for importers
    escape_user_message_markup,
    wrap_user_message,
)

# Declared per harness rather than listed as a capability set: whether a
# ``kiro-cli logout`` retires a running child is a fact about how that harness signs
# in, so it is derived from that harness's declaration. A function and not an
# ``ACP_BACKENDS_*`` set because it is not vocabulary -- see the projection's own
# docstring for why neither module is a legal home for the set form.
from kiro_crew.agent_sdk.host_auth import (  # noqa: E402,F401 - re-exported for importers
    backends_retired_by_host_logout,
)
from kiro_crew.recovery.ladder import (  # noqa: E402 - see the re-export note above
    SESSION_RECOVERY_MAX_ATTEMPTS,
)
from kiro_crew.rejection_reason import rejection_reason_text

logger = logging.getLogger(__name__)

# ── ACP Event Kinds ──

EVENT_TEXT_CHUNK = "text_chunk"
EVENT_THINKING_CHUNK = "thinking_chunk"
EVENT_TOOL_CALL = "tool_call"
EVENT_TOOL_CALL_UPDATE = "tool_call_update"
EVENT_TOOL_RESULT = "tool_result"
#: The ``tool_status`` values that mean a tool call REACHED a terminal state.
#:
#: One definition rather than one per site, because three sites have to agree on
#: it and cannot be checked against each other: the two update parsers decide
#: whether an output-less frame still reports its status, and the runner's result
#: handler decides whether to close the call in the durable record. A set that
#: drifts between them either invents a closer the stream never sent or records
#: ``unknown`` for an outcome the stream did report.
TERMINAL_TOOL_STATUSES = frozenset({"completed", "failed", "cancelled", "canceled", "refused"})
EVENT_PERMISSION_REQUEST = "permission_request"
#: An MCP server's elicitation, turned around by the harness as a server->client
#: request (``METHOD_ELICITATION_CREATE`` or ``METHOD_KAS_MCP_ELICITATION``).
#: Carries :attr:`AcpEvent.elicitation`; the consumer answers it through the
#: driver's ``answer_elicitation``. Yielded only to a consumer that declared it
#: can put the ask to a person (``accepts_elicitation``); every other consumer's
#: request is declined by the driver before it would be yielded, so no consumer
#: that never heard of this kind can leave the tool call hanging. See
#: :mod:`kiro_crew.acp.elicitation`.
EVENT_ELICITATION_REQUEST = "elicitation_request"
EVENT_COMPLETE = "complete"
EVENT_COMPACTION_STATUS = "compaction_status"
EVENT_CLEAR_STATUS = "clear_status"
EVENT_AGENT_SWITCHED = "agent_switched"
EVENT_MCP_OAUTH_REQUEST = "mcp_oauth_request"
# Agent's own task/TODO list snapshot, recovered from the `todo_list` tool's
# rawOutput. Not an ACP-native update kind — see KIRO_TOOL_TODO_LIST.
EVENT_TODO_UPDATE = "todo_update"
# A claude model message ended on its text and the turn went on (``acp.reply_end``).
EVENT_REPLY_END = "reply_end"
EVENT_MCP_SERVER_INITIALIZED = "mcp_server_initialized"
EVENT_MCP_SERVER_INIT_FAILURE = "mcp_server_init_failure"
EVENT_SUBAGENT_LIST = "subagent_list"
EVENT_SUBAGENT_ACTIVITY = "subagent_activity"
EVENT_STEER_QUEUED = "steer_queued"
EVENT_STEER_CONSUMED = "steer_consumed"
EVENT_STEER_CLEARED = "steer_cleared"
#: kiro-cli dropped every steer it was still holding, unread, because
#: ``_session/steer/clear`` asked it to (``AgentExecutionUserMessageCleared``).
#: Not KAS's ``steering_cleared``, which arrives after a turn ends and names steers
#: the turn already read (``EVENT_STEER_CLEARED``).
EVENT_STEER_DROPPED = "steer_dropped"
#: A typed :class:`StructuredStatus` from the EXECUTION LAYER (the versioned
#: ``kirocrew/status`` extension on a routed ``session/update`` frame, or the
#: watchdog's own post-stall classification). Never derived from model text —
#: see :meth:`StructuredStatus.from_meta` and the origin rule in
#: ``AcpSessionHandle._handle_update``.
EVENT_STRUCTURED_STATUS = "structured_status"
#: The ENGINE moved the turn onto another model, or reported that it could not
#: (kiro-cli's KAS or V2 engine). Carries an ``engine_fallback.ModelFallbackNotice``
#: on :attr:`AcpEvent.model_fallback`; see ``acp/engine_fallback.py``.
EVENT_MODEL_FALLBACK = "model_fallback"
#: A harness reported something the person should see outside the reply, carried on
#: :attr:`AcpEvent.harness_notice`: ``acp/harness_notices.py``, ``acp/raw_sdk_tasks.py``.
EVENT_HARNESS_NOTICE = "harness_notice"

# ── ACP Protocol Methods ──

METHOD_INITIALIZE = "initialize"
METHOD_SESSION_NEW = "session/new"
METHOD_SET_MODEL = "session/set_model"
METHOD_SET_MODE = "session/set_mode"
METHOD_PROMPT = "session/prompt"
METHOD_CANCEL = "session/cancel"
METHOD_REQUEST_PERMISSION = "session/request_permission"
#: Standard ACP client method: the agent asks the client to put an MCP server's
#: elicitation to the person. Fields flat on ``params`` (``mode``, ``message``,
#: ``requestedSchema`` or ``elicitationId`` + ``url``) next to ``sessionId`` and
#: ``toolCallId``. Answered ``{"action": ..., "content"?: ...}``.
METHOD_ELICITATION_CREATE = "elicitation/create"
METHOD_SESSION_UPDATE = "session/update"
METHOD_METADATA = "_kiro.dev/metadata"
METHOD_COMMANDS_EXECUTE = "_kiro.dev/commands/execute"
# The ``_session/steering`` request codex-acp and claude-agent-acp
# (``ACP_BACKENDS_STEERING_REQUEST``) take a user's mid-turn message on, and the
# outcomes that decide delivery.
METHOD_SESSION_STEERING = "_session/steering"
# goose's own mid-turn steer request, ``{sessionId, expectedRunId, prompt}``,
# answered ``{runId, messageId}``; spoken by ``AcpClient`` and the shared handle.
METHOD_GOOSE_SESSION_STEER = "_goose/unstable/session/steer"
# Members of ``ACP_BACKENDS_STEERING_REQUEST`` whose own steer request a driver
# speaks in place of ``_session/steering``, which they never advertise: offered a
# steer without the handshake's ``_meta.steering.supported``. Read by
# ``AcpClient`` and by the shared runtime's ``AcpSessionHandle`` alike.
OWN_STEERING_REQUEST_METHODS: dict[str, str] = {ACP_BACKEND_GOOSE: METHOD_GOOSE_SESSION_STEER}
STEERING_INJECTED = "injected"
STEERING_STARTED_NEW_TURN = "startedNewTurn"
# Bounds on what a session holds for steers it has sent and not settled: at most
# this many at once, each at most this long. A steer past either bound takes the
# caller's queue path instead, which has its own limits.
MAX_STEERING_ANSWERS = 16
MAX_STEERING_TEXT_CHARS = 64_000
# How long a steer waits for the adapter's answer. The dashboard composer awaits
# the steer inside its send request, which the browser aborts after 10s
# (``SEND_ABORT_MS``), so an answer slower than this sends the steer down the
# caller's queue path instead of leaving the request to time out.
STEERING_ANSWER_WAIT_SECS = 8.0
# kiro-cli's request to drop every steer it holds and has not yet handed to the
# turn (``ACP_BACKENDS_STEER_RETRACT``), and how long its answer is waited for.
# The answer comes from kiro-cli's request handler, not from the turn, so a
# healthy session answers in milliseconds.
METHOD_SESSION_STEER_CLEAR = "_session/steer/clear"
STEER_CLEAR_ANSWER_WAIT_SECS = 5.0


METHOD_SESSION_LOAD = "session/load"
#: The other standard restore verb, for an agent that keeps sessions but does not
#: implement full loading: it restores the session WITHOUT replaying the previous
#: messages. Its request and response carry the same fields as ``session/load``'s,
#: which is why one membership set (``ACP_BACKENDS_RESUME_WITHOUT_LOAD``) decides
#: which of the two a harness is sent rather than each having a restore path.
METHOD_SESSION_RESUME = "session/resume"
#: Copies a stored session into a new one and answers the new ``sessionId``; the
#: source is left untouched. Advertised as ``sessionCapabilities.fork``.
METHOD_SESSION_FORK = "session/fork"
# kiro-cli extension: evict a session from the multiplexed process, freeing its
# transcript/context + reaping its MCP children. Without this the shared
# kiro-cli process retains every session's state for its whole lifetime, so RSS
# grows without bound as sessions accumulate. Handler: acp_agent.rs -> Session
# ManagerRequestData::TerminateSession (self.sessions.remove + handle.shutdown).
METHOD_SESSION_TERMINATE = "_kiro.dev/session/terminate"
#: KAS's equivalent. Its extension namespace is ``_kiro/`` (no ``.dev``). It
#: disposes the resident session AND removes its persisted record. Both are wanted
#: on an ordinary teardown — the disposal is the memory reclaim ``terminate``
#: exists for, and the record is what would otherwise accumulate. Takes the same
#: ``{"sessionId": ...}`` params and is idempotent: an unknown id answers success.
#: An engine that advertises ``sessionCapabilities.close`` also has the evict-only
#: ``session/close`` below, which keeps the record (``KasHarness.release``).
METHOD_KAS_SESSION_DELETE = "_kiro/session/delete"
#: KAS's manual compaction verb. A REQUEST with ``{"sessionId": ...}`` params,
#: answered ``{"success": bool}`` once the summary is committed; a successful run
#: emits ``summarization_completed`` before the answer. It is how a user's
#: ``/compact`` reaches KAS: sent as ``session/prompt`` text the model just writes a
#: summary and the context does not shrink. Advertised in ``initialize``'s
#: ``_meta.kiro.extensionMethods`` and forwarded by kiro-cli's relay.
METHOD_KAS_SESSION_COMPACT = "_kiro/session/compact"
#: KAS's in-place rewind to before a user message. A REQUEST with
#: ``{"sessionId", "messageId"}`` (the id KAS reports for a prompt as a
#: ``user_message_id_assigned`` session_info_update), answered
#: ``{"success": bool, "affectedFiles": [...], "totalFiles": int}``. It appends a
#: ``tombstone`` row that hides that message and everything after it from the
#: model, and restores files that write tools in the hidden range changed. Refused
#: while a turn runs. Not listed in ``extensionMethods``: the engine announces it
#: as ``_meta.kiro.checkpoints``. Driven live against kiro-cli 2.32.0's relay: the
#: model's next answer left the reverted prompt out.
METHOD_KAS_CHECKPOINT_REVERT = "_kiro/checkpoint/revertMultiple"
#: KAS's own verbs behind kiro-cli's ``/context <sub>``, ``/knowledge`` and ``/code``.
#: Each is a REQUEST taking ``{"sessionId", "subcommand", ...}`` and answering
#: ``{"success": bool, "message"?: str, ...}``; each is listed in ``initialize``'s
#: ``_meta.kiro.extensionMethods``. The dashboard's slash gate sends them for a
#: person's typed command (``dashboard/kas_local_commands.py``), never the model.
METHOD_KAS_SESSION_CONTEXT = "_kiro/session/context"
METHOD_KAS_KNOWLEDGE = "_kiro/knowledge"
METHOD_KAS_CODE_INTELLIGENCE = "_kiro/codeIntelligence"
#: The STANDARD ACP evict verb, for a host that implements it. codex-acp does: it
#: drops the session from its local map and unsubscribes the Codex thread, so the
#: sessionId stops answering while the thread's own record survives on the Codex
#: side -- the same evict-not-delete shape as kiro-cli's ``terminate``. A REQUEST,
#: answered with ``{}``; sent as a notification the adapter ignores it and the
#: session stays resident, which is the leak this verb exists to close. Also
#: idempotent: closing an already-closed id answers ``{}`` again. Measured on
#: codex-acp 1.11.0; the gated test
#: ``test_codex_session_mcp.py::test_real_codex_acp_session_close_evicts`` re-runs
#: that measurement on every install that has the adapter, and the lane pins
#: its release in ``test/real_adapters/package.json``.
#:
#: KAS serves it from an engine that advertises ``sessionCapabilities.close``: it
#: disposes the session in memory and keeps the record, which a later
#: ``session/load``, from a restarted process too, replays (KAS 0.66.22 and 0.66.26
#: through kiro-cli 2.27.1 and 2.29.0; captured within one process, KAS 0.66.62
#: through kiro-cli 2.34.0, in ``test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl``).
METHOD_SESSION_CLOSE = "session/close"
#: The standard ACP delete verb, advertised as ``sessionCapabilities.delete``. A
#: REQUEST with ``{"sessionId": ...}``, answered ``{}``. pi-acp serves it by
#: unlinking pi's session file and dropping the id from its own session map
#: (pi-acp 0.0.34), so it is how a disposable pi session's record goes.
METHOD_SESSION_DELETE = "session/delete"
METHOD_COMPACTION_STATUS = "_kiro.dev/compaction/status"
METHOD_CLEAR_STATUS = "_kiro.dev/clear/status"
METHOD_AGENT_SWITCHED = "_kiro.dev/agent/switched"
METHOD_MCP_OAUTH_REQUEST = "_kiro.dev/mcp/oauth_request"
METHOD_MCP_SERVER_INITIALIZED = "_kiro.dev/mcp/server_initialized"
METHOD_MCP_SERVER_INIT_FAILURE = "_kiro.dev/mcp/server_init_failure"
#: Appended to a session-start timeout's MCP progress when EVERY server the
#: session put on the wire has reported READY -- a roster member that reported
#: an init failure is named in the ``failed:`` bucket instead, and then the
#: stall may well be in it. The count before it covers only the session-injected
#: roster -- on kiro-cli the broker stubs Kiro Crew injects -- not the agent
#: spec's own servers and not the backend's session-start steps after MCP init;
#: without this note a complete count read as "MCP is up, so MCP is the
#: problem". The fraction already says every server reported, so the note adds
#: only the conclusion. One string for both start paths
#: (``AcpRuntime._mcp_init_progress`` and ``AcpClient._mcp_timeout_progress``)
#: so their messages cannot drift.
MCP_ROSTER_COMPLETE_NOTE = "the stall is later in session startup, not in those servers"
METHOD_KAS_MCP_STATUS = "_kiro/mcp/status"
METHOD_KAS_TOOLS_CHANGED = "_kiro/tools/didChange"
#: Engine -> client notification: the host fail-closed this session's MCP on its
#: governance verdict. ``params`` carries ``sessionId`` and ``reason``;
#: ``api_failure`` means the governance READ itself failed (transient -- an
#: undeclared readiness wait ends the start early if the host then names none
#: of the managed servers), ``admin_disabled`` is a real policy verdict and
#: keeps the ordinary path.
METHOD_KAS_MCP_GOVERNANCE_DISABLED = "_kiro/mcp/governance_disabled"
#: The client-side reset KAS runs an explicit MCP sign-in through. With
#: ``startOAuth`` true the engine keeps its OAuth callback listener open for the
#: whole connect attempt; the ``authorizationUrl`` on a failed ``_kiro/mcp/status``
#: entry comes from a passive attempt whose listener is already closed.
METHOD_KAS_MCP_RESET_SERVER = "_kiro/mcp/resetServer"
#: Engine -> client request carrying the consent URL of that sign-in. It names
#: neither the session nor the server.
METHOD_KAS_OPEN_EXTERNAL_URL = "_kiro/openExternalUrl"
#: KAS's spelling of ``elicitation/create``: the engine turns an MCP server's
#: elicitation around as this server->client request, with the elicitation
#: fields NESTED under ``params.elicitation`` next to ``sessionId`` and
#: ``toolCallId``. Same answer shape as the standard method. A client that does
#: not answer (a -32601) makes the engine report ``cancel`` to the server, so the
#: elicitation-gated tool fails silently rather than asking.
METHOD_KAS_MCP_ELICITATION = "_kiro/mcp/elicitation"
#: Engine -> client request carrying the model's own question (KAS's
#: ``user_input`` tool): ``{sessionId, toolCallId, question, options}``. Sent only
#: to a client that declares ``_meta.kiro.userInput``. The answer is
#: ``{"action": "answered", "answer": <text>}``; KAS hands only an ``answered``
#: with a non-empty ``answer`` to the model, and every other reply (``dismissed``,
#: an error) becomes "move on to the next phase", which the tool tells the model
#: to read as yes. Kiro Crew therefore always answers ``answered``
#: (``acp/elicitation.py``).
METHOD_KAS_USER_INPUT = "_kiro/userInput"
METHOD_SUBAGENT_LIST_UPDATE = "_kiro.dev/subagent/list_update"
METHOD_KIRO_SESSION_UPDATE = "_kiro.dev/session/update"
METHOD_SET_CONFIG_OPTION = "session/set_config_option"
#: ``configId`` under which KAS exposes the session model. KAS implements no
#: ``session/set_model``, so this is the only way to switch a model on it.
MODEL_CONFIG_ID = "model"
# The reasoning-effort ``configId`` is per harness, so it is resolved through
# ``effort_config_option_id`` (re-exported above) rather than named by a constant
# here: codex-acp spells it ``reasoning_effort`` and claude-agent-acp spells it
# ``effort``, and a single constant beside ``MODEL_CONFIG_ID`` would read as one
# shared spelling and be written to the wrong adapter.

#: JSON-RPC 2.0 reserved error code for an unrecognized method.
JSONRPC_METHOD_NOT_FOUND = -32601

# kiro-cli exposes its task/TODO list as an ordinary tool call whose real name
# arrives in `_meta.kiro.toolName` (the visible `title` is a prose sentence like
# "Creating task list: …", so it is NOT a reliable discriminator). Note this is
# NOT the ACP `plan` session update: kiro-cli 2.14.0 never emits `plan` (claude's
# is read by `acp.plan_checklist`), so the kiro TODO list is recovered from this
# tool's rawOutput instead.
KIRO_TOOL_TODO_LIST = "todo_list"
# Hard cap on tasks retained per slot. The list is agent-authored and reaches
# the browser on every reconnect, so it is bounded server-side.
TODO_TASKS_MAX = 200
# Per-task text cap — keeps one pathological entry from bloating every payload.
TODO_TEXT_MAX = 500
# Per-task id cap. kiro-cli numbers its tasks ("1", "2", ...), but the id is
# provider-authored and is retained per row (in the snapshot, in a person's
# override, in a cold-start pin), so it is bounded like the text.
TODO_ID_MAX = 64

# Capabilities we advertise during `initialize`.
#
# Nothing is advertised that has no inbound handler. Kiro Crew serves two
# server-initiated requests on every harness, `session/request_permission` and
# `elicitation/create`; everything else reaches `_reject_unknown_server_request`
# and comes back `-32601 method not found`.
#
# `elicitation` is declared because both drivers answer it (see
# :mod:`kiro_crew.acp.elicitation`). The declaration is what makes a standard
# ACP harness forward an MCP server's elicitation at all: the schema marks
# `elicitation/create` as gated on this capability, so without the key the ask
# never leaves the agent. It is not inert either way, which is why it is never
# declared ahead of the handler and `test_acp_client_capabilities.py` pins the
# two together. It does not move TOOL APPROVALS: codex-acp
# (`@agentclientprotocol/codex-acp`, `src/CodexElicitationHandler.ts`) recognises
# a tool approval as a message-only form and routes it through
# `session/request_permission` whatever the client declared
# (`shouldUseAcpElicitation` returns false for a message-only form); only a
# form WITH fields and a URL ask consult `clientCapabilities.elicitation`, and
# those are the asks this handler renders. Measured, not only read:
# `test_codex_session_mcp_approval.py` drives the pinned codex-acp with
# this very dict declared and sees the command approval arrive as
# `session/request_permission` (the live fixture
# `codex/command-approval-elicitation-declared-live.jsonl`). Codex's own command
# approvals never pass through its elicitation handler at all
# (`handleCommandExecution` -> `requestPermission`). Without the key codex
# answers a URL ask through `session/request_permission` and cancels a form
# with fields. opencode's ACP server routes tool permissions through
# `requestPermission` and never calls the SDK's `unstable_createElicitation`;
# pi's gated `bash` call is measured in `test_pi_real_adapter.py` under Crew's
# own handshake and arrives as `session/request_permission`; kiro-cli, KAS and
# goose never send `elicitation/create`, and claude-agent-acp sends it for
# AskUserQuestion, an MCP server's ask and a model-refusal retry. Both modes are
# declared because both are rendered: a form from the requested schema, and a URL the person opens.
#
# `fs` and `terminal` stay false for the same reason, and always have: Kiro Crew
# does not serve the agent's file or terminal requests over ACP -- the agent uses
# its own tools for that, and advertising them would invite requests we have no
# handler for.
ACP_CLIENT_CAPABILITIES: dict = {
    "fs": {"readTextFile": False, "writeTextFile": False},
    "terminal": False,
    "elicitation": {"form": {}, "url": {}},
}

# The variable kiro-cli reads to name the application driving it, and the name
# Crew gives. kiro-cli puts it on the user-agent of EVERY request it sends to its
# own model backend (``clientApp/<value>``), which is the only place a
# backend-side record can tell a Crew-driven request apart. ``clientInfo.name``
# in ``initialize`` does not reach there: kiro-cli keeps that in its telemetry and
# on the ``AWS_EXECUTION_ENV`` of the tools it spawns, never on its own requests.
# ``acp.client.CLIENT_NAME`` (``clientInfo.name``) is this same constant, so one
# filter string (``clientApp/kirocrew``, ``acp-client/kirocrew``) finds Crew on both.
KIRO_CLI_CLIENT_APPLICATION_ENV = "KIRO_CLI_CLIENT_APPLICATION"
KIRO_CLI_CLIENT_APPLICATION = "kirocrew"

# ── ACP Backend Identifiers ──
# DEFINED in :mod:`kiro_crew.acp_backends` and re-exported from the import block
# at the top of this module, so ``from kiro_crew.acp.types import ACP_BACKEND_*``
# resolves here for its ~19 call sites.
#
# The definitions live outside this package: importing anything under
# ``kiro_crew.acp`` executes its ``__init__`` (client + runtime), so the loader's
# field metadata and the dashboard's PATCH allowlist cannot read them from here
# without dragging that in, and would each need a literal copy of the selectable
# list. ``acp_backends`` imports nothing from this package, so it can be the
# single code owner.
#
# The selectable set is not a constant either: it is a REGISTRY an edition
# extends (``register_selectable_backend``). A frozen ``ACP_BACKENDS_SELECTABLE``
# snapshot here would be read before boot registration and silently miss it.

# ── Capability membership ──
# The ``ACP_BACKENDS_*`` capability sets are DEFINED in the leaf module
# ``kiro_crew.acp_backends`` and re-exported by the import above, so
# ``from kiro_crew.acp.types import ACP_BACKENDS_STEER`` resolves. They live there
# for the same reason the backend identifiers do: a consumer outside this package
# must be able to ask a capability question without importing ``kiro_crew.acp``,
# whose ``__init__`` pulls in the client and runtime.

# ── Provider labels ──
# The backend identity key persisted in the session map. It indexes three
# things, so every producer must agree on it: resume compatibility
# (detect_provider_switch), session-map persistence, and session-file cleanup
# routing. Defined here rather than in providers.acp because session.py needs
# the vocabulary and cannot import that module at module scope.
#
# An absent label means kiro-cli, which is the default backend.
PROVIDER_LABEL_DEFAULT = "acp"
PROVIDER_LABEL_CLAUDE = "claude_code"
PROVIDER_LABEL_KAS = "kas"
PROVIDER_LABEL_CODEX = "codex"
PROVIDER_LABEL_OPENCODE = "opencode"
PROVIDER_LABEL_PI = "pi"
PROVIDER_LABEL_GOOSE = "goose"
PROVIDER_LABEL_DEEPSEEK = "deepseek"
PROVIDER_LABEL_COPILOT = "copilot"
PROVIDER_LABEL_STRANDS = "strands"
PROVIDER_LABEL_MIMOCODE = "mimocode"

#: Backend id -> its label. The mapping is what ``provider_label`` resolves
#: through, so a harness's label and the answer a session persists under are one
#: fact rather than a constant here and a branch in ``providers.acp``. Closed on
#: purpose: an id absent from it persists as a kiro session, which is why
#: ``test_harness_parity`` asserts the keys are exactly ``ACP_BACKENDS_KNOWN``.
#:
#: kiro-cli's own id is the empty string and its label is the DEFAULT, so it is a
#: row here like every other harness rather than the value a missing row falls
#: back to -- the fallback exists for an id this build does not know at all.
PROVIDER_LABEL_BY_BACKEND: dict = {
    ACP_BACKEND_KIRO: PROVIDER_LABEL_DEFAULT,
    ACP_BACKEND_KAS: PROVIDER_LABEL_KAS,
    ACP_BACKEND_STRANDS: PROVIDER_LABEL_STRANDS,
    ACP_BACKEND_CLAUDE: PROVIDER_LABEL_CLAUDE,
    ACP_BACKEND_CODEX: PROVIDER_LABEL_CODEX,
    ACP_BACKEND_OPENCODE: PROVIDER_LABEL_OPENCODE,
    ACP_BACKEND_MIMOCODE: PROVIDER_LABEL_MIMOCODE,
    ACP_BACKEND_PI: PROVIDER_LABEL_PI,
    ACP_BACKEND_GOOSE: PROVIDER_LABEL_GOOSE,
    ACP_BACKEND_DEEPSEEK: PROVIDER_LABEL_DEEPSEEK,
    ACP_BACKEND_COPILOT: PROVIDER_LABEL_COPILOT,
}

# KAS reads only fs.readTextFile / fs.writeTextFile / terminal from the top
# level of clientCapabilities; every other capability it honours lives under
# _meta.kiro. The ones there are CALLBACK capabilities — KAS calls back into the
# client to service them. The settings channel is opened because that is how a
# client selects KAS feature flags; ``openExternalUrl`` is covered below.
#
# ``hooks`` stays undeclared although ``acp/kas_wire.py`` serves all three of its
# methods. Kiro Crew's own turn loop already fires every hook event this surface
# can serve for a KAS session, and its PreToolUse can BLOCK a tool on exit 2;
# announcing would run each hook twice and hand the agent a path whose output is
# only a context note.
#
# ``openExternalUrl`` is declared because it is the only channel an MCP OAuth
# consent URL reaches the client on: without it the engine has nowhere to send
# the link of a sign-in Crew starts with ``_kiro/mcp/resetServer``, and a remote
# OAuth server never connects.
#
# ``userInput`` is declared so the model's own questions (KAS's ``user_input``
# tool) arrive as ``_kiro/userInput`` with their options and a free-text answer,
# put to the person on the same card as an MCP elicitation. Undeclared, KAS
# sends them as a permission request whose Deny reaches the model as "yes".
# The handler (``acp/elicitation.py``) ships with this flag: declared without
# one, the method-not-found would turn into the same "yes".
#
# ``secretStorage`` is NOT in this constant: the spawn adds it to a copy while
# ``agent.kas_persist_mcp_sign_in`` is on (the default; ``acp/kas_secret_storage.py``),
# and every other callback stays undeclared (= false).
KAS_CLIENT_CAPABILITIES: dict = {
    **ACP_CLIENT_CAPABILITIES,
    "_meta": {"kiro": {"settings": {}, "openExternalUrl": True, "userInput": True}},
}

# ── Claude backend permission modes ──
# Values written into a per-session settings.local.json
# ``permissions.defaultMode`` for the ``ACP_BACKEND_CLAUDE`` backend.
# ``default`` = per-tool approval; ``auto`` = the SDK auto-accept mode
# (Auto-mode / permission-UI parity). ``AcpClient._write_claude_local_settings``
# is the writer; these exist so it and the client's ``permission_mode`` kwarg
# share one vocabulary rather than duplicating string literals.
CC_PERMISSION_MODE_DEFAULT = "default"
CC_PERMISSION_MODE_AUTO = "auto"
# NOT a mode Crew ever selects, and never written: it is the one value the
# adapter treats as "never call the host back at all", which would take a claude
# session out of the host gate entirely. Named so that value has one spelling
# here rather than a literal at each guard.
#
# It does NOT describe an inherited file. The settings writer is create-or-decline
# and never READS a file it did not author, so a ``bypassPermissions`` already
# sitting in a user's own ``settings.local.json`` (or in ``~/.claude``) is never
# stripped. ``AcpClient._pin_claude_starting_mode`` moves a session that starts in
# it to ``default``, but not every session (its docstring names which); one it
# skips keeps the mode, and its tool calls do not reach the host gate. That is the
# disclosed boundary recorded on ``_write_claude_local_settings``, not something
# this constant closes.
CC_PERMISSION_MODE_BYPASS = "bypassPermissions"

# ── ACP Session Update Types ──

UPDATE_USER_MESSAGE_CHUNK = "user_message_chunk"
UPDATE_AGENT_MESSAGE_CHUNK = "agent_message_chunk"
UPDATE_AGENT_THOUGHT_CHUNK = "agent_thought_chunk"
UPDATE_TOOL_CALL = "tool_call"
UPDATE_TOOL_CALL_UPDATE = "tool_call_update"
UPDATE_PLAN = "plan"
UPDATE_AVAILABLE_COMMANDS = "available_commands_update"
UPDATE_CURRENT_MODE = "current_mode_update"
UPDATE_CONFIG_OPTION = "config_option_update"
UPDATE_SESSION_INFO = "session_info_update"
UPDATE_USAGE = "usage_update"
UPDATE_NOTICE = "notice"

# Updates we recognise but don't yet surface (plumbing-only). Listed here so the
# "unhandled session update" log doesn't fire for them.
KNOWN_SESSION_UPDATES = frozenset(
    {
        UPDATE_USER_MESSAGE_CHUNK,
        UPDATE_AGENT_MESSAGE_CHUNK,
        UPDATE_AGENT_THOUGHT_CHUNK,
        UPDATE_TOOL_CALL,
        UPDATE_TOOL_CALL_UPDATE,
        UPDATE_PLAN,
        UPDATE_AVAILABLE_COMMANDS,
        UPDATE_CURRENT_MODE,
        UPDATE_CONFIG_OPTION,
        UPDATE_SESSION_INFO,
        UPDATE_USAGE,
        UPDATE_NOTICE,
        "compaction_update",
        "compaction_summary_chunk",
    }
)

# Reserved tool argument carrying the agent's own one-line reason for a call.
# It is what the dashboard's concise tool label ("simplified tool names") shows
# instead of the literal invocation, so a missed key silently degrades every
# pill back to raw command text. These are the CANONICAL spellings — our tool
# schemas declare the snake_case name and kiro-cli echoes some calls back in
# ``rawInput`` with it camelCased — but they are not the only ones on the wire:
# models paraphrase the name (``__purpose``, ``__thinking_purpose``, …). Read
# via ``_dispatch.extract_tool_purpose()``, which prefers these two and then
# falls back to ``_dispatch.is_tool_purpose_key()`` shape matching; never index
# one literal.
TOOL_PURPOSE_KEYS: tuple[str, ...] = ("__tool_use_purpose", "__toolUsePurpose")

# ── ACP Permission Outcomes ──

OUTCOME_SELECTED = "selected"
OUTCOME_CANCELLED = "cancelled"
OPTION_ALLOW_ONCE = "allow_once"
OPTION_ALLOW_ALWAYS = "allow_always"


def rejection_reason_meta(reason: str) -> dict[str, Any] | None:
    """The response ``_meta`` that carries *reason* to KAS, or None for none."""
    text = rejection_reason_text(reason)
    return {"kiro": {"rejectionReason": text}} if text else None


# ── Stop Reasons ──

STOP_REASON_CANCELLED = "cancelled"
STOP_REASON_END_TURN = "end_turn"
# Model-side content refusal ("response declined by the model"). Non-retryable:
# retrying the same prompt hits the same refusal, so chat_runner surfaces an
# actionable message instead of churning the retry ladder.
STOP_REASON_REFUSAL = "refusal"
# The Kiro service's own spelling of a content-filter refusal, as it appears in
# the ``stopReason`` field of a ``_kiro.dev/metadata`` notification. It is
# NORMALISED to ``STOP_REASON_REFUSAL`` on the ``EVENT_COMPLETE`` that follows
# (see ``RefusalInfo``), so no consumer outside ``acp/`` ever compares against
# it; named here so the parser and its tests share one literal.
STOP_REASON_CONTENT_FILTERED_WIRE = "CONTENT_FILTERED"
# Signalled by the ACP layer when a genuinely-wedged (stale) turn was probed via
# session/cancel and got no ack within the grace window — a confirmed wedge, not
# a done-but-missing-frame turn (which acks and completes normally). The
# dashboard routes this to reset+resume+continue-nudge auto-recovery.
STOP_REASON_STALE_RECOVER = "stale_recover"
# Signalled by the session handle when the backend never finished the turn within
# the turn ceiling: no complete frame arrived, so the turn's text is cut off.
STOP_REASON_TIMEOUT = "timeout"
# Signalled by the per-session watchdog when an in-flight tool was judged dead
# / stuck / UNKNOWN-past-budget and the session was cancelled. Kept in the
# "error:" family so callers without a dedicated branch fall back to the
# generic error handling; chat_runner routes it to a dedicated recovery
# (continue-nudge, NOT a verbatim re-run of the original message).
STOP_REASON_TOOL_STALL = "error: tool stall"
# Signalled by the ACP layer when automatic compaction reported `failed`
# and the backend then abandoned the turn (no prompt response, no
# end_turn) past the post-failure budget. Kept in the "error:" family so
# callers without a dedicated branch fall back to generic error handling;
# it deliberately triggers NO retry — the user-visible compaction notice
# already explains what happened, and this only releases the slot.
STOP_REASON_COMPACTION_FAILED = "error: compaction failed"
# Signalled by the session handle when a session/cancel got no ack within the
# cancel grace window and the runtime is still up: the caller is unblocked with
# this completion and the runtime is kept for its other sessions. Kept in the
# "error:" family, so it classifies as ``failed``; to the caller that sent the
# cancel it is that cancel, left unanswered.
STOP_REASON_CANCEL_UNACKED = "error: cancel unacked"

# ── Stop-reason classes ──
#
# ``EVENT_COMPLETE`` only says a stream/turn ENDED; it is not proof the work
# succeeded. Every entry that consumes a completion (main chat, sub-agent run,
# nested child, task runner) maps the raw ``stop_reason`` onto ONE of these
# classes through :func:`classify_stop_reason`, so the terminal/wait state a
# task lands in cannot drift between entries. The classes are the task-level
# vocabulary of ``docs/system-specs/modules/subagent.md`` ("Stop reason →
# state"): ``succeeded`` is a normal end of turn; ``stalled`` and
# ``recovering`` are RECOVERABLE (bounded continue-nudge budget, then
# ``failed``); ``cancelled`` and ``failed`` are terminal.
STOP_CLASS_SUCCEEDED = "succeeded"
STOP_CLASS_STALLED = "stalled"
STOP_CLASS_RECOVERING = "recovering"
STOP_CLASS_CANCELLED = "cancelled"
STOP_CLASS_FAILED = "failed"

#: Bounded continue-nudge budget shared by every entry that recovers a
#: ``stalled`` / ``recovering`` completion. The main chat's
#: ``slot._tool_stall_retries`` and the sub-agent run's ``_stop_recovery_used``
#: both count against this same number, so a wedged turn is retried the same
#: number of times whichever surface it runs on. The number itself is the
#: recovery ladder's L3 in-place budget (``recovery.ladder``), the one place
#: every session-level retry count is defined; this name is its re-export for
#: the stop-reason consumers.
STOP_RECOVERY_MAX_RETRIES = SESSION_RECOVERY_MAX_ATTEMPTS

#: Prefix of the "error:" family (transport / process failures the ACP layer
#: synthesises a completion for). Kept as one literal so no consumer spells
#: ``startswith("error:")`` on its own.
_STOP_REASON_ERROR_PREFIX = "error:"


@dataclass(frozen=True)
class StopClass:
    """Classification of one ``EVENT_COMPLETE.stop_reason``.

    ``name`` is one of the ``STOP_CLASS_*`` constants. ``recoverable`` is True
    exactly for ``stalled`` and ``recovering``: the turn may be continued IN
    PLACE (a continue-nudge on the same session, never a verbatim re-run of
    the original task) within :data:`STOP_RECOVERY_MAX_RETRIES`, after which
    the run is ``failed``. ``retryable`` is True for the generic ``error:``
    family — an infrastructure failure the caller may re-queue the ORIGINAL
    message for (pipe death, process exit) — and False for a refusal, a
    non-transient compaction failure and an unknown reason, which repeat
    identically. ``known`` is False for a reason this table does not
    recognise; such a reason is still classified ``failed`` so it can never be
    mistaken for success, and callers may log it as unexpected.
    """

    name: str
    stop_reason: str
    recoverable: bool = False
    retryable: bool = False
    known: bool = True

    @property
    def is_success(self) -> bool:
        return self.name == STOP_CLASS_SUCCEEDED

    @property
    def is_terminal_failure(self) -> bool:
        return self.name == STOP_CLASS_FAILED


def classify_stop_reason(
    stop_reason: str | None,
    *,
    compaction_transient: bool = False,
) -> StopClass:
    """Map a raw ACP ``stop_reason`` onto its :class:`StopClass`.

    The single mapping every completion consumer uses (see the table in
    ``docs/system-specs/modules/subagent.md``):

    - ``end_turn`` / absent → ``succeeded``
    - ``error: tool stall`` → ``stalled`` (recoverable)
    - ``stale_recover`` → ``recovering`` (recoverable)
    - ``cancelled`` → ``cancelled``
    - ``error: compaction failed`` → ``failed``, or ``recovering`` when the
      ACP layer recorded the compaction failure as transient
      (*compaction_transient*)
    - ``refusal`` → ``failed`` (never retried: the same prompt refuses again)
    - any other ``error:*`` → ``failed`` (retryable: transport / process death)
    - anything else → ``failed``, ``known=False``

    An absent reason (``""``/``None``) is a normal end of turn: providers that
    never populate the field would otherwise fail every run.
    """
    reason = stop_reason or ""
    if reason in ("", STOP_REASON_END_TURN):
        return StopClass(STOP_CLASS_SUCCEEDED, reason)
    if reason == STOP_REASON_TOOL_STALL:
        return StopClass(STOP_CLASS_STALLED, reason, recoverable=True)
    if reason == STOP_REASON_STALE_RECOVER:
        return StopClass(STOP_CLASS_RECOVERING, reason, recoverable=True)
    if reason == STOP_REASON_CANCELLED:
        return StopClass(STOP_CLASS_CANCELLED, reason)
    if reason == STOP_REASON_COMPACTION_FAILED:
        if compaction_transient:
            return StopClass(STOP_CLASS_RECOVERING, reason, recoverable=True)
        return StopClass(STOP_CLASS_FAILED, reason)
    if reason == STOP_REASON_REFUSAL:
        return StopClass(STOP_CLASS_FAILED, reason)
    if reason.startswith(_STOP_REASON_ERROR_PREFIX):
        return StopClass(STOP_CLASS_FAILED, reason, retryable=True)
    return StopClass(STOP_CLASS_FAILED, reason, known=False)


# ── Approval Modes ──

APPROVAL_AUTO = "auto"
APPROVAL_INTERACTIVE = "interactive"


@dataclass
class JsonRpcRequest:
    """Outbound JSON-RPC 2.0 request."""

    method: str
    params: dict[str, Any]
    id: int
    jsonrpc: str = "2.0"

    def to_dict(self) -> dict[str, Any]:
        return {
            "jsonrpc": self.jsonrpc,
            "id": self.id,
            "method": self.method,
            "params": self.params,
        }


@dataclass
class JsonRpcMessage:
    """Inbound JSON-RPC 2.0 message (response or notification)."""

    id: Any = None
    method: str | None = None
    result: Any = None
    error: Any = None
    params: Any = None
    #: Set by ``AcpRuntime._reader_loop`` when this frame carried no
    #: ``sessionId`` and so was fanned out to MORE THAN ONE registered session.
    #: Such a frame names no owner: at most one of the recipients produced it and
    #: nothing says which, so a consumer must not read it as its own activity.
    #: False for a routed frame, and False for a fanout to a lone session (which
    #: IS the sole owner). Not part of the wire format -- ``from_dict`` never
    #: sets it.
    fanout_no_owner: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JsonRpcMessage":
        """Build a JsonRpcMessage from a parsed JSON-RPC frame."""
        return cls(
            id=data.get("id"),
            method=data.get("method"),
            result=data.get("result"),
            error=data.get("error"),
            params=data.get("params"),
        )

    def is_response_for(self, req_id: int) -> bool:
        # A JSON-RPC *response* carries an id + result/error and NO method.
        # The id space for our outbound requests (prompt, initialize, ...) is
        # independent of the agent's inbound *request* id space (server→client
        # session/request_permission), so the two can collide on the same
        # integer.  Requiring method is None ensures an inbound permission
        # request whose id happens to equal the in-flight prompt's req_id is
        # NOT misread as that prompt's completion (which would end the turn
        # early and leave the real tool permission unanswered → stuck turn).
        return self.id == req_id and self.method is None

    def is_method(self, name: str) -> bool:
        return self.method == name


@dataclass
class RefusalInfo:
    """Why the model declined a turn -- one shape for every harness.

    A refusal is DETERMINISTIC (the same prompt hits the same filter), so the
    thing a user needs is not a retry but the reason. Harnesses report that
    reason very unevenly: the Kiro service sends a category, a canned
    explanation and sometimes a model that would accept the request
    (``ACP_BACKENDS_STRUCTURED_REFUSAL``); Anthropic's adapter sends the word
    ``refusal`` and nothing else; a harness not yet written will send something
    in between. Rather than a card per harness, every harness fills whatever
    fields it has and leaves the rest EMPTY -- never a guessed value -- and the
    single refusal card renders a line per non-empty field.

    Every field is provider text bound for the dashboard: producers redact all
    of them before they land here. A harness that reports no reason at all
    (Anthropic's bare ``refusal`` stop reason) produces no instance -- the
    stop reason alone drives the dashboard branch.
    """

    #: Provider's refusal class in its own spelling (``CYBER``). Empty = unknown.
    category: str = ""
    #: Provider's own words, already redacted. Empty = none given.
    explanation: str = ""
    #: A model the provider says would take the request. Empty = none named.
    recommended_model: str = ""


@dataclass
class AcpPromptStats:
    """Stats from the last ACP prompt."""

    event_count: int = 0
    text_chunks: int = 0
    tool_calls: list[tuple[str, str]] = field(default_factory=list)
    context_pct: float = 0.0
    # Raw token counts from the adapter's usage_update {used, size}. context_pct
    # is derived as used/size*100, but the dashboard token TEXT must use the
    # real served window (size) — re-deriving it on the frontend from the model
    # id (e.g. assuming 1M for "[1m]") can disagree with the window the adapter
    # actually divided by, inflating the displayed "X / Y tokens". 0 = unknown.
    context_used_tokens: int = 0
    context_window_tokens: int = 0
    # True once a real ``usage_update {used, size}`` has set the token counts
    # above. When set, those counts (and the ``context_pct`` derived from them)
    # are AUTHORITATIVE: kiro's separately-streamed ``_kiro.dev/metadata``
    # ``contextUsagePercentage`` must NOT overwrite ``context_pct`` (it can
    # disagree with used/size — measuring a different window — which would make
    # the dashboard show a headline % inconsistent with the "used / total"
    # token text). Also gates the pct-only ``_backfill_context_window`` so a
    # registry-derived window never clobbers real served counts. Defaults False
    # and re-inits per turn, carried across turns alongside the counts.
    context_tokens_from_usage: bool = False
    # The smallest ``size`` this session reported for its model (``acp.claude_usage_window``).
    context_window_reported_min: int = 0
    # Per-turn billing credits summed from kiro's _kiro.dev/metadata
    # meteringUsage (unit="credit"). 0 for providers that bill in tokens.
    credits: float = 0.0
    # Per-turn token counts from the PromptResponse (the claude-agent-acp
    # adapter reports them there; kiro-cli's response carries none, so these
    # stay 0 on the kiro path). Accumulated like ``credits``; reset per turn
    # by ``carry_over()``.
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # Per-turn cost delta in USD, derived from the adapter's session-cumulative
    # ``usage_update.cost.amount`` via ``apply_cost_cumulative``. Reset per turn
    # by ``carry_over()``.
    cost_usd: float = 0.0
    # Last seen session-cumulative cost — the baseline the next reading is
    # delta'd against. SESSION state: survives ``carry_over()`` like the
    # context fields, or every turn would re-bill the whole session's spend.
    cost_session_usd: float = 0.0
    # The ACP session ``cost_session_usd`` was measured on. Lets a restore of
    # that SAME session keep the baseline (see ``restore_cost_session``).
    cost_baseline_sid: str = ""
    # True while the adapter's counter holds spend Crew never saw: a restored
    # session's ledger is brought back from the harness's own transcript, so
    # its first reading includes everything billed before this process. The
    # next reading is adopted as the baseline and bills nothing.
    cost_baseline_unknown: bool = False
    # True while ``context_pct`` reads 0.0 only because a compaction dropped the
    # counts and no fresh telemetry has re-derived them. Distinguishes "the
    # transcript is empty" from "the transcript's size is unknown" — the two are
    # indistinguishable by value, and a consumer that reads the second as the
    # first sees a session that just hit its context ceiling as brand new.
    # Cleared the moment a real percentage or usage_update lands.
    context_pct_unknown: bool = False
    # The structured refusal this turn's metadata reported, if any. Written by
    # the ``_kiro.dev/metadata`` tracker when the notification carries a
    # ``refusal`` payload (``ACP_BACKENDS_STRUCTURED_REFUSAL``), read by the
    # ``EVENT_COMPLETE`` builder to fold onto the terminal. PER-TURN: the
    # notification precedes the terminal by milliseconds and describes only
    # this turn, so ``carry_over()`` drops it -- a refusal that survived into
    # the next turn would brand an ordinary answer as declined.
    refusal: "RefusalInfo | None" = None
    # The KAS engine's own measurement of this turn (``kas_profile`` module): the
    # context breakdown and time to first token. PER-TURN, dropped by
    # ``carry_over()``, so a replayed or late frame cannot reach a later turn.
    kas_profile: "dict[str, Any] | None" = None
    # The context-window occupancy, in tokens, after each model call this turn,
    # kept as a running sum, the number of readings and the first reading (see
    # ``note_metadata_frame``). Fixed size however many calls the turn makes.
    # PER-TURN: ``carry_over()`` drops all three.
    call_context_sum: int = 0
    call_readings: int = 0
    first_call_reading: int = 0
    # Credit entries the turn's ``meteringUsage`` listed. kiro-cli lists one per
    # model call, which is how ``to_turn_usage`` tells a reading that belongs to
    # no call (the frame sent when a session opens) from one that does.
    # PER-TURN like ``credits``.
    metered_calls: int = 0

    def carry_over(self) -> "AcpPromptStats":
        """Return fresh per-turn stats carrying this turn's context state.

        Event/tool/credit counters are per-turn and start at zero; the context
        state describes the SESSION and must survive the re-init, or every turn
        boundary would re-report an empty context.
        """
        return AcpPromptStats(
            context_pct=self.context_pct,
            context_used_tokens=self.context_used_tokens,
            context_window_tokens=self.context_window_tokens,
            context_tokens_from_usage=self.context_tokens_from_usage,
            context_window_reported_min=self.context_window_reported_min,
            context_pct_unknown=self.context_pct_unknown,
            cost_session_usd=self.cost_session_usd,
            cost_baseline_sid=self.cost_baseline_sid,
            cost_baseline_unknown=self.cost_baseline_unknown,
        )

    def reset_context_state(self) -> None:
        """Drop ALL context state when the runtime is re-bound to a new session.

        The inverse commitment of :meth:`carry_over`: that method preserves the
        context fields because they describe the SESSION — which is exactly why
        they must NOT survive a warm-pool handoff, where the runtime outlives
        whatever it did before the re-bind. Stale stats handed to a new chat
        make ``check_context_usage`` fire compaction on an empty conversation.

        Everything returns to dataclass defaults, window included: a handoff
        may re-apply a different model post-claim, and a window measured before
        the re-bind has no claim to describe the next session.

        ``context_pct_unknown`` deliberately resets to ``False``, NOT ``True``:
        the claimed runtime serves a fresh, never-prompted ``session/new``, so
        "confirmed empty" is the accurate reading. Flagging it unknown would
        collide with the flag's existing meaning — "the backend compacted this
        session in place" — which the background-session recycle decision reads
        as a recycle-now signal (``pct == 0.0 and unknown``); a just-claimed
        provider must not match that predicate.
        """
        self.context_pct = 0.0
        self.context_used_tokens = 0
        self.context_window_tokens = 0
        self.context_tokens_from_usage = False
        self.context_window_reported_min = 0
        self.context_pct_unknown = False
        # The adapter's cumulative cost counter belongs to the OLD session; the
        # fresh session/new starts it at zero, so a kept baseline would
        # under-count the first turns (any new reading below the stale baseline
        # only survives via the monotonic reset guard).
        self.cost_session_usd = 0.0
        self.cost_baseline_unknown = False

    def note_pct_reported(self) -> None:
        """Mark ``context_pct`` as backed by real telemetry.

        Called wherever a percentage or usage_update is applied, so a zero that
        follows a compaction stops reading as "unknown" once the backend says
        what the compacted transcript actually costs.
        """
        self.context_pct_unknown = False

    def terminal_refusal(self, stop_reason: str) -> tuple[str, "RefusalInfo | None"]:
        """Fold this turn's refusal evidence onto a terminal's stop reason.

        A structured refusal recorded from metadata wins: the terminal's own
        reason is unreliable there (Kiro reports ``end_turn`` after streaming
        the canned explanation as text), so the reason is rewritten to
        ``STOP_REASON_REFUSAL`` and the payload attached. Every other reason --
        including a bare ``refusal`` (Anthropic's spelling, passed through by
        every harness) -- is returned untouched with ``None``: the dashboard's
        refusal branch keys on the stop reason, and its card renders ``None``
        as the field-less card, so a payload with nothing in it would add
        nothing.
        """
        if self.refusal is not None:
            return STOP_REASON_REFUSAL, self.refusal
        return stop_reason, None

    def begin_cost_session(self, session_id: str) -> None:
        """Start the cost baseline for a session this process just created.

        A ``session/new`` opens a fresh ledger in the adapter, so its counter
        starts at zero and every later reading is spend Crew can see.
        """
        self.cost_session_usd = 0.0
        self.cost_baseline_sid = session_id or ""
        self.cost_baseline_unknown = False

    def restore_cost_session(self, session_id: str) -> None:
        """Set the cost baseline for a session restored by load or resume.

        The claude harness restores a resumed session's cost ledger from its
        own transcript, so the counter does NOT restart at zero: it carries the
        session's whole lifetime spend. A baseline measured on this same session
        (the adapter process restarted under a live client) still describes
        that ledger and is kept. Any other baseline -- a fresh client after a
        gateway restart, or one measured on a different session -- cannot, so
        the next reading is adopted as the baseline instead of billed.
        """
        sid = session_id or ""
        if sid and sid == self.cost_baseline_sid and not self.cost_baseline_unknown:
            return
        self.cost_session_usd = 0.0
        self.cost_baseline_sid = sid
        self.cost_baseline_unknown = True

    def apply_cost_cumulative(self, cumulative: float) -> None:
        """Fold a session-cumulative cost reading into the per-turn delta.

        The adapter reports cost as a running session total, so the per-turn
        figure is the movement since the last reading. Two readings carry spend
        Crew cannot attribute, and both bill nothing and rebase:

        - the first reading after ``restore_cost_session`` found no usable
          baseline: it includes spend billed before this process;
        - a reading BELOW the stored baseline: the ledger was restored to a
          total Crew never saw, so taking it whole would re-bill the lifetime.

        Under-counting one turn is bounded; re-billing a session's lifetime is
        not. Each case logs a WARNING so a gap in the usage rows explains
        itself. The caller validates the value (finite, non-negative) at the
        ``parse_usage_cost`` chokepoint.
        """
        if self.cost_baseline_unknown:
            logger.warning(
                "cost baseline unknown for restored session %s: adopting "
                "cumulative $%.6f as the baseline; this reading bills $0",
                self.cost_baseline_sid or "(unknown)",
                cumulative,
            )
            self.cost_baseline_unknown = False
            self.cost_session_usd = cumulative
            return
        delta = cumulative - self.cost_session_usd
        if delta < 0:
            logger.warning(
                "cost cumulative for session %s fell from $%.6f to $%.6f: "
                "rebasing; this reading bills $0",
                self.cost_baseline_sid or "(unknown)",
                self.cost_session_usd,
                cumulative,
            )
            delta = 0.0
        self.cost_usd += delta
        self.cost_session_usd = cumulative

    def apply_prompt_token_usage(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int,
        cache_write_tokens: int,
    ) -> None:
        """Accumulate the PromptResponse's turn-scoped token counts.

        Accumulated (not assigned) to mirror ``credits``: the counters are
        per-turn and ``carry_over()`` zeroes them at the turn boundary, so a
        turn that sees one response reads identically either way, and one that
        sees several sums them. Callers validate at the
        ``parse_prompt_token_usage`` chokepoint.
        """
        self.input_tokens += int(input_tokens)
        self.output_tokens += int(output_tokens)
        self.cache_read_tokens += int(cache_read_tokens)
        self.cache_write_tokens += int(cache_write_tokens)

    def note_metadata_frame(self, pct: float | None, metering: object) -> None:
        """Record what one ``_kiro.dev/metadata`` frame says about the turn's calls.

        kiro-cli sends one frame after every model call, carrying the
        ``contextUsagePercentage`` that call left, and closes the turn with a
        frame whose ``meteringUsage`` lists one credit entry per call and
        repeats the last percentage. So a frame with metering is counted by its
        credit entries and its percentage is not recorded a second time; any
        other frame records one call's context in tokens.

        ``pct`` is the caller's sanitized percentage, ``None`` when the frame had
        none. A reading needs a known window, so with the window unknown the
        turn still counts its metered calls but sums no context. A real
        ``usage_update`` makes the meter authoritative and the percentage is not
        applied, so nothing is recorded from it either. Shared by the
        ``AcpClient`` and ``AcpSessionHandle`` metadata trackers, called after
        the percentage has been applied, so the two paths cannot drift.
        """
        if isinstance(metering, list):
            self.metered_calls += sum(
                1 for entry in metering if isinstance(entry, dict) and entry.get("unit") == "credit"
            )
            return
        if pct is None or self.context_tokens_from_usage:
            return
        if self.context_window_tokens > 0:
            reading = round(self.context_window_tokens * pct / 100.0)
            if self.call_readings == 0:
                self.first_call_reading = reading
            self.call_context_sum += reading
            self.call_readings += 1

    def to_turn_usage(self) -> "TurnUsage":
        """One ``TurnUsage`` carrying every billing dimension this turn filled.

        The single source of truth for stats → event conversion: every
        ``EVENT_COMPLETE`` construction site uses this instead of hand-filling
        fields, so a backend that bills in cost/tokens (the claude seam) and
        one that bills in credits (kiro) both surface whatever they reported.
        A backend that sends neither cost, token counts nor per-call metadata
        leaves those dimensions at their zero defaults, so the result is
        byte-identical to ``TurnUsage(credits=...)`` (harness parity).

        The model-call count and context sum come from ``note_metadata_frame``.
        A turn that recorded exactly one reading more than it metered calls
        leaves out its first reading: that is the frame a session sends when it
        opens, which arrives ahead of the first call and measures no call. Any
        other mismatch keeps every reading, and so does a turn whose metering
        frame never arrived (a cancelled first turn whose frame missed the
        bounded read after its answer then counts the session-open reading). A
        turn that compacts mid-way records kiro-cli's post-compaction report
        like a call's reading, so its sum is approximate.
        """
        context_sum = self.call_context_sum
        readings = self.call_readings
        if self.metered_calls and readings == self.metered_calls + 1:
            context_sum -= self.first_call_reading
            readings -= 1
        return TurnUsage(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            # Anthropic's "cache write" is a cache-creation charge.
            cache_creation_tokens=self.cache_write_tokens,
            cost_usd=self.cost_usd,
            credits=self.credits,
            num_turns=self.metered_calls or readings,
            context_sum_tokens=context_sum,
        )

    @staticmethod
    def sanitize_pct(value: object) -> float | None:
        """Coerce a raw context-usage percentage to a real [0, 100] float.

        Both the kiro-cli ``contextUsagePercentage`` and the KAS
        ``usagePercentage`` fields feed this. Returns ``None`` for a missing or
        unparseable value (the caller leaves the meter untouched). A malformed
        number (NaN, ±inf, or a huge finite like 1e308) is clamped — NaN via its
        self-inequality — so ``context_pct`` is always valid JSON and never
        overflows the downstream ``round(win * pct / 100)``.
        """
        if value is None:
            return None
        try:
            pct = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            # OverflowError: a JSON integer beyond float range — malformed
            # telemetry must degrade to "absent", never abort the active turn.
            return None
        return 0.0 if pct != pct else min(max(pct, 0.0), 100.0)

    def backfill_context_window(self, pct: float, model_id: str) -> None:
        """Derive window/used tokens from the model registry when only a
        percentage is available.

        kiro-cli 2.10+ metadata and KAS ``context_usage`` both give a percentage
        with no ``usage_update {used, size}``. Shared by the AcpClient and
        AcpSessionHandle paths so both report the same context-meter token
        counts. No-op once a real usage_update has
        set authoritative counts. ``model_id`` is the caller's resolved id (the
        kiro-agent ``currentModelId``, else the user-picked alias). Resolves the
        window through ``model_registry.model_window`` (operator window > kiro-list
        cache > registry > heuristic) and only backfills a KNOWN window, leaving 0 for a
        genuinely-unknown model so the frontend's own authoritative window drives
        the meter. A real ``usage_update.size`` always wins. A surviving
        ``context_window_tokens`` (e.g. kept across a compaction reset — the
        model did not change) outranks the registry, since the served size can
        differ from the static entry.
        """
        if self.context_tokens_from_usage:
            return  # a real usage_update already set authoritative counts
        win = self.context_window_tokens
        if not win or win <= 0:
            if not model_id:
                return
            # Deferred import: model_registry is a leaf module, but importing it
            # at module scope would drag it into the very early types import.
            from kiro_crew import model_registry

            if not model_registry.has_known_window(model_id):
                return
            reg_win = model_registry.model_window(model_id)
            if not reg_win or reg_win <= 0:
                return
            win = int(reg_win)
            self.context_window_tokens = win
        # sanitize_pct already clamps live telemetry, but a caller may pass a raw
        # pct here; guard the multiply so a stray NaN/inf can never overflow.
        safe_pct = 0.0 if pct != pct else min(max(pct, 0.0), 100.0)
        self.context_used_tokens = round(win * safe_pct / 100.0)

    def reset_after_compaction(self) -> None:
        """Drop the usage counts after a successful compaction.

        The compacted transcript's true size is unknown until the next turn's
        telemetry reports it, and the pre-compaction counts no longer describe
        the session. Keeping them would re-broadcast a stale meter, and —
        worse — a stale ``context_tokens_from_usage=True`` gates
        ``_track_metadata`` / ``_backfill_context_window``, so even a fresh
        post-compaction metadata percentage could never correct it. The window
        is kept: the model did not change, so the served window still holds.

        The zeroed ``context_pct`` is flagged unknown, not empty: a consumer
        that recycles or compacts on a threshold would otherwise read a session
        sitting at its ceiling as freshly started and leave it in place, paying
        the backend's own auto-compaction over and over.
        """
        self.context_tokens_from_usage = False
        self.context_used_tokens = 0
        self.context_pct = 0.0
        self.context_pct_unknown = True

    def rebase_to_window(self, window_tokens: int) -> None:
        """Re-anchor the token stats to a new model's context window.

        Called after a mid-session ``session/set_model``: the previous model's
        window no longer describes the session, and ``context_tokens_from_usage``
        must drop so the next metadata percentage can re-derive against the new
        model (a stale True gates ``_backfill_context_window`` forever when the
        new model streams only ``contextUsagePercentage``). ``context_used_tokens``
        is kept — the transcript is unchanged and token counts are roughly
        model-independent — and ``context_pct`` is recomputed against the new
        window when it is known. Pass 0 for an unknown window: window AND pct
        zero out (the old model's pct must not ship in the reset broadcast),
        so downstream consumers fall back to their own model-derived value
        until the next turn's telemetry re-derives real numbers.
        """
        self.context_tokens_from_usage = False
        self.context_window_reported_min = 0
        if window_tokens and window_tokens > 0:
            self.context_window_tokens = int(window_tokens)
            if self.context_used_tokens > 0:
                pct = self.context_used_tokens / window_tokens * 100.0
                self.context_pct = round(min(max(pct, 0.0), 100.0), 1)
        else:
            self.context_window_tokens = 0
            self.context_pct = 0.0


# The event, the per-turn usage it carries and the structured-status extension live
# in their own modules; this path stays the import path for every name they define.
from kiro_crew.acp.types_event import (  # noqa: E402,F401 - re-exported for importers
    AcpEvent,
    _command_from_tool_params,
    _normalize_to_kebab,
)
from kiro_crew.acp.types_status import (  # noqa: E402,F401 - re-exported for importers
    _STATUS_BOOL_FIELDS,
    _STATUS_STR_FIELDS,
    _STATUS_STR_MAX,
    PROGRESS_SOURCE_CHECKPOINT,
    PROGRESS_SOURCE_PROCESS_EVIDENCE,
    PROGRESS_SOURCE_STREAM_EVENT,
    PROGRESS_SOURCE_TOOL_OUTPUT,
    STATUS_EXTENSION_KEY,
    STATUS_EXTENSION_VERSION,
    STATUS_ORIGIN_EXECUTION_LAYER,
    STATUS_ORIGIN_LIVENESS_ORACLE,
    STATUS_PHASE_RECOVERING,
    STATUS_PHASE_RUNNING,
    STATUS_PHASE_STARTING,
    STATUS_PHASE_WAITING,
    STATUS_PHASES,
    WAIT_REASON_CHILDREN,
    WAIT_REASON_DEPENDENCY,
    WAIT_REASON_INPUT,
    WAIT_REASON_PERMISSION,
    WAIT_REASON_RETRY,
    WAIT_REASONS,
    StructuredStatus,
)
from kiro_crew.acp.types_usage import TurnUsage  # noqa: E402,F401 - re-exported for importers
