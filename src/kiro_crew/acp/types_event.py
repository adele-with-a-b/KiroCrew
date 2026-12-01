"""``AcpEvent``: the structured event a harness's stream is read into.

Moved whole out of :mod:`kiro_crew.acp.types`, which stays the import path and
re-exports every name defined here, together with the two helpers its
``shell_command`` reads the command through: ``_command_from_tool_params`` and the
``_normalize_to_kebab`` casing it applies to a ``use_aws`` operation name.
"""

from __future__ import annotations

import json
import re as _re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.types_usage import TurnUsage

if TYPE_CHECKING:  # the two names AcpEvent's string annotations read
    from kiro_crew.acp.types import RefusalInfo
    from kiro_crew.acp.types_status import StructuredStatus


def _normalize_to_kebab(name: str) -> str:
    """Convert PascalCase/camelCase to kebab-case for consistent deny matching.

    ``DeleteStack`` → ``delete-stack``, ``send-command`` → ``send-command``
    (already kebab, unchanged). This ensures the security deny globs (which are
    authored in kebab-case, e.g. ``*delete-stack*``) match regardless of whether
    kiro-cli or the LLM sends the AWS API PascalCase name or the CLI kebab name.

    The transform is injective within the space of valid AWS operation names
    (single-word PascalCase identifiers), so it cannot wrongly DENY a benign op
    by colliding with a destructive one: AWS operation names are globally unique
    per service, and the kebab form of each is equally unique.
    """
    # Insert hyphen before uppercase runs: "DeleteStack" → "Delete-Stack" → "delete-stack"
    s = _re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", name)
    s = _re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", s)
    return s.lower()


def _command_from_tool_params(params: dict) -> str | None:
    """Recover the verifiable command string from a shell tool's params dict.

    Returns the raw command for the Bash-style ``{"command": ...}`` shape, a
    synthesized ``aws <service> <operation> …`` line for the structured
    kiro-cli ``use_aws`` shape, or None when neither shape is present (the
    caller then falls back to deny-by-default).

    The ``use_aws`` synthesis serializes ``parameters`` / ``positional_args``
    into the tail so the security gate scans the FULL payload — a shell
    command smuggled inside ``ssm send-command`` parameters (e.g.
    ``{"commands": ["cat ~/.aws/credentials"]}``) is visible to
    ``is_sensitive_bash_command`` / ``audit_bash_exfiltration``, and
    destructive operations (``delete-stack``) match the built-in deny globs.
    Both fields come from the structured tool call kiro-cli executes, not
    from any LLM-authored display text, so they are trustworthy inputs for
    the gate (unlike ``title``/``description``).

    Security hardening:
    - **Casing normalization**: ``operation_name`` is normalized from
      PascalCase/camelCase to kebab-case before synthesis, so the deny globs
      (authored in kebab) match regardless of the casing kiro-cli or the LLM
      sends. Without this, ``DeleteStack`` silently bypasses ``*delete-stack*``.
    - **Whitespace fail-closed**: ``service_name`` and ``operation_name``
      containing whitespace return None (deny-by-default) rather than
      synthesizing a multi-token string that could confuse downstream parsers.
    - **Best-effort caveat**: the serialized ``parameters`` tail uses
      ``json.dumps`` whose escaping (``\\"``, ``\\\\``) may render embedded
      payloads in a form the shell-text matchers were not authored for. This is
      acceptable for a single-user tool but is not a complete smuggling defense.
    """
    cmd = params.get("command")
    if isinstance(cmd, str) and cmd:
        return cmd
    service = params.get("service_name")
    operation = params.get("operation_name")
    if isinstance(service, str) and service and isinstance(operation, str) and operation:
        # Fail-closed: reject tokens containing whitespace — a multi-token
        # service_name or operation_name could confuse regex-based deny rules.
        if _re.search(r"\s", service) or _re.search(r"\s", operation):
            return None
        # Normalize operation_name to kebab-case so deny globs match regardless
        # of input casing (PascalCase API names like "DeleteStack" and CLI-style
        # "delete-stack" both produce "delete-stack"). service_name is left as-is
        # because AWS CLI services are already single lowercase tokens
        # ("cloudformation", "s3api", "dynamodb") and normalizing them would
        # incorrectly hyphenate ("cloud-formation") breaking deny regex matches.
        operation_norm = _normalize_to_kebab(operation)
        parts = ["aws", service, operation_norm]
        region = params.get("region")
        if isinstance(region, str) and region:
            parts.append(f"--region {region}")
        parameters = params.get("parameters")
        if isinstance(parameters, dict) and parameters:
            # The backend chooses this shape, so the encoder can be pushed past
            # its recursion ceiling, and ``RecursionError`` is a
            # ``RuntimeError``: unguarded it escapes into the hook gate and the
            # skill-read note, which read this property while the turn runs, and
            # kills the turn. The helper carries the unencodable-value arm
            # verbatim: a value whose repr still holds the real bytes stays
            # scannable. Imported here rather than at module scope because
            # ``_dispatch`` imports THIS module.
            from kiro_crew.acp._dispatch import UNSERIALISABLE_SIBLING_VALUE, _dumps_degraded

            rendered = _dumps_degraded(parameters, sort_keys=True)
            # A refusal leaves a placeholder where the payload was, and the
            # parameters tail is the only place a smuggled command
            # (``ssm send-command`` and its ``commands``) appears. Returning the
            # command without it would hand the security checks a string that
            # reads as complete, so fail closed instead: no command means the
            # caller's deny-by-default arm refuses the call.
            if rendered == UNSERIALISABLE_SIBLING_VALUE:
                return None
            parts.append(rendered)
        positional = params.get("positional_args")
        if isinstance(positional, list) and positional:
            parts.append(" ".join(str(p) for p in positional))
        return " ".join(parts)
    return None


@dataclass
class AcpEvent:
    """Structured event from kiro-cli ACP stream."""

    kind: str  # text_chunk, tool_call, permission_request, complete
    text: str = ""
    tool_call_id: str = ""
    title: str = ""
    #: The backend's OWN ``title`` for a tool_call / tool_call_update frame,
    #: untouched. ``title`` above is the DISPLAY label ``select_tool_title``
    #: picks, which prefers a shell call's model-authored ``rawInput.description``
    #: -- so it is model-controlled and must never feed a security decision.
    #: This field is what kiro-agent's MCP wrapper stamps as
    #: ``@<serverName>/<toolName>`` from its own tool config, and it is the only
    #: title the out-of-band directive claim (``directive_tool_from_call``) reads.
    #: Empty when the frame carried none.
    wire_title: str = ""
    #: A native KAS child's finished call only (``acp.kas_child_finished``): the
    #: string its PostToolUse hooks match, uncut -- the parser's redacted title of
    #: the call, as the parent's own call is matched by. ``title`` stays display text.
    hook_subject: str = ""
    tool_kind: str = ""
    tool_purpose: str = ""
    context_usage_pct: float = 0.0
    stop_reason: str = ""
    #: Set on ``EVENT_COMPLETE`` when the turn ended in a model-side refusal.
    #: ``stop_reason`` is then always ``STOP_REASON_REFUSAL`` -- the Kiro
    #: service's ``CONTENT_FILTERED`` metadata is folded onto it here so the
    #: dashboard has one branch, and the structured fields travel alongside.
    #: ``None`` on every other terminal, including a plain ``end_turn`` whose
    #: metadata said nothing about a refusal.
    refusal: "RefusalInfo | None" = None
    #: Set on ``EVENT_MODEL_FALLBACK``: the engine's fallback decision, an
    #: ``engine_fallback.ModelFallbackNotice``. ``None`` on every other event.
    model_fallback: Any = None
    #: A ``HarnessNotice``, or a ``raw_sdk_tasks`` ``TaskEndNotice`` / ``RetryNotice``,
    #: on ``EVENT_HARNESS_NOTICE``; a ``HarnessNotice`` on the chunk an adapter notice rides.
    harness_notice: Any = None
    #: True when Kiro Crew fabricated this terminal event because the provider
    #: omitted its result frame. Consumers must not treat it as raw completion
    #: evidence even when compatibility requires ``stop_reason=end_turn``.
    synthetic_completion: bool = False
    #: True on ``EVENT_COMPLETE`` when the harness's own answer to the prompt carried
    #: token counts. Claude Code's adapter sends them only for a prompt it started.
    answer_reported_usage: bool = False
    request_id: str | int = ""
    options: list[dict[str, str]] = field(default_factory=list)
    #: The offered allow ids by kind (``"once"``/``"always"``), as the builder classified them.
    offered_allow: dict[str, str] = field(default_factory=dict)
    tool_input: str = ""
    #: True when the provider-facing tool input had secret/exfiltration bytes
    #: removed before it was placed in ``tool_input``.  This is provenance only:
    #: the original bytes never ride this display event.  Approval surfaces use
    #: it to refuse a durable command grant for a value the user could not see.
    tool_input_redacted: bool = False
    #: The tool's result text. One consumer reads a control marker out of this
    #: string rather than out of a structured field: the MCP App render marker
    #: (``mcp_apps_render.find_marker``). A session directive is NOT selected
    #: from here: its marker is display-only and the parked record is claimed by
    #: the tool CALL's input digest (``session_directive.call_input_digest``),
    #: so a backend that re-serialises, duplicates or caps the result body
    #: cannot lose the directive. See
    #: docs/system-specs/modules/agent-host-contract.md §9.
    tool_output: str = ""
    #: SHA-256 and UTF-8 byte length of the full redacted result before the
    #: display-only ``tool_output`` bound. Empty digest plus -1 means the frame
    #: carried no result payload; a measured empty payload has byte length 0.
    tool_output_digest: str = ""
    tool_output_bytes: int = -1
    #: ``(fingerprint, section)`` for every credential redacted from the result,
    #: from ``security.credential_sources.tool_output_fingerprints``. Keyed
    #: digests only: the dashboard uses them to name where a credential in a
    #: later reply came from, and the value itself is never carried.
    tool_output_credentials: tuple[tuple[str, str | None], ...] = ()
    tool_final: bool = False  # True when this tool_result is the final (status=completed) update
    #: The backend's own status on this ``tool_call_update``, verbatim and
    #: unmapped: ``completed``, ``failed``, and whatever else it sends.
    #:
    #: ``tool_final`` is NOT a substitute. It is true only for ``completed``,
    #: because the transcript paths that read it credit and finalise a successful
    #: call -- so a FAILED tool leaves it false and every consumer keyed on it
    #: skips the frame. A durable record must not: a call that failed reached a
    #: terminal state and has to be recorded as failed rather than left open and
    #: swept up later as an unknown outcome.
    tool_status: str = ""
    usage: TurnUsage = field(default_factory=TurnUsage)
    raw_tool_params: dict | None = (
        None  # original tool params before diff conversion (for file-chip snapshots)
    )
    # MCP OAuth notification fields (EVENT_MCP_OAUTH_REQUEST):
    server_name: str = ""
    oauth_url: str = ""
    #: The parsed ask of an ``EVENT_ELICITATION_REQUEST``, as
    #: ``ElicitationRequest.as_dict()`` renders it for a card: ``mode``,
    #: ``message``, the ``fields`` of a form or the ``url`` of a URL ask, plus
    #: ``request_id`` and ``tool_call_id``. ``request_id`` and ``tool_call_id``
    #: on the event itself carry the same ids. None on every other kind.
    elicitation: dict[str, Any] | None = None
    #: True when this text chunk is a backend CONTROL NOTICE that arrived as
    #: ordinary assistant text -- today only the claude adapter's compaction
    #: notices, which it emits as plain ``agent_message_chunk`` content with no
    #: marker of any kind (see ``parse_claude_compaction_notice``).
    #:
    #: The chunk is still delivered, because classifying one is a GUESS about
    #: prose and a layer that dropped it would turn any wrong guess into deleted
    #: model output. This flag lets a consumer show the text while not counting it
    #: as the turn's own ANSWER -- the distinction the dashboard needs to decide
    #: whether a compacted turn still owes a reply. Recognition stays in the ACP
    #: layer: a consumer that re-parsed the text would be re-deciding a protocol
    #: question it does not own.
    control_notice: bool = False
    #: True when this ``agent_message_chunk`` named no ``messageId``. Provenance
    #: only, and only meaningful for a harness in
    #: ``ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR``: there model text always names
    #: its item and the adapter's own chunks never do, so the missing id is what
    #: tells a provider failure written as text apart from the model's answer
    #: (``AcpSessionHandle._run_turn``). Other harnesses leave the id off model
    #: text too, and nothing reads the flag for them.
    unattributed: bool = False
    #: The backend's id for the model message a text chunk belongs to, from the
    #: chunk's ``messageId``. claude-agent-acp stamps the provider's API message
    #: id here, which is what its ``session/fork`` accepts as a fork point. Empty
    #: when the frame carried none.
    message_id: str = ""
    #: True when this event was SYNTHESIZED by the client rather than read off a
    #: backend frame. Only the claude compaction terminal sets it: an automatic
    #: compaction sends no terminal of its own, so one is manufactured once the
    #: turn ends (``AcpClient._settle_claude_compaction``). A consumer that
    #: treats a compaction terminal as a MID-TURN segment boundary must NOT do so
    #: for a synthesized one -- it arrives after every text chunk of the turn, so
    #: acting on it as a boundary discards whatever the backend produced after
    #: compacting.
    synthesized: bool = False
    # Native subagent list (EVENT_SUBAGENT_LIST) — kiro-cli per-subagent state.
    subagents: list[dict[str, Any]] | None = None
    #: True when the frame behind this event named no owner and was fanned out to
    #: several sessions on one runtime (see ``JsonRpcMessage.fanout_no_owner``).
    #: A consumer must not read such an event as ITS OWN activity -- it is
    #: another tenant's traffic. Set by the roster broadcast (which never names
    #: an owner), by the compaction, clear and agent-switch notices and the steer
    #: echoes when their frame was fanned out, and by the MCP registration
    #: notifications when the frame did not name this session -- a registration
    #: frame MAY carry a ``params.sessionId``, and one that does is owned by the
    #: session it names. A ``session/update`` names its session by protocol and is
    #: routed to it, so its events leave the flag clear.
    #: The same event kind reached through a routed ``session/update`` (the KAS
    #: sub-agent lifecycle path) leaves it False, because that frame belongs to
    #: exactly one session.
    runtime_global: bool = False
    # Owning sub-agent session id (EVENT_SUBAGENT_ACTIVITY) — ties a tool call
    # to a specific native sub-agent card.
    sub_session_id: str = ""
    auto_reject_reason: str = ""  #: an ``AUTO_REJECT_*`` on an auto-rejected ``Blocked:`` notice
    # Agent TODO-list snapshot (EVENT_TODO_UPDATE) — normalised
    # {description, tasks:[{id,text,completed}]}. Every todo_list command
    # returns the WHOLE list, so this is a full snapshot, never a delta.
    todo: dict[str, Any] | None = None
    # Provider-set canonical signal: True when this tool call is a shell/exec
    # command. Each provider maps its own vocabulary (ACP kind=="execute", CC
    # tool name "Bash") onto this one flag, so the dashboard validation layer
    # exempts shell commands from the tool-name length cap without hardcoding
    # provider-specific tool_kind literals (which silently re-break on every
    # engine migration / tool rename).
    is_shell: bool = False
    #: PROVENANCE flags for the child-fidelity gate (see child_low_fidelity).
    #: raw_params_trusted: raw_tool_params came from the tool_call cache (a
    #: frame this client parsed), not the permission payload's agent-authored
    #: inline fallback. shell_classified: is_shell reflects a resolved
    #: classification (cache hit), not the miss-default False.
    raw_params_trusted: bool = False
    shell_classified: bool = False
    tool_call_id_reused: bool = False  # args contradict the id's cached ones: refused
    #: spawn_target: the agent a KAS sub-agent spawn will start, read from the
    #: engine-written ``_meta.kiro.consent.resource`` of a consent-classified
    #: request (``_dispatch.kas_consent_tool``). Empty on every other event. The
    #: hook gate vets it against ``capabilities.spawn`` before anything is asked.
    spawn_target: str = ""
    #: tool_identity_trusted: tool_name below came from a provenance-verified
    #: adapter-authored identity channel, never a title or inline fallback.
    #: Security gates must require this flag in addition to a recognized name.
    tool_identity_trusted: bool = False
    #: mcp_identity_trusted: mcp_server_name/tool_name below were populated
    #: from a provenance-verified source — the origin-scoped tool_call caches
    #: (permission path) or ``_meta.kiro`` on the tool_call frame itself —
    #: never an inline/agent-authored fallback. Mirrors ``raw_params_trusted``:
    #: ``child_mcp_identity_trusted`` requires this flag IN ADDITION to
    #: non-empty identity fields, so a future population path that forgets it
    #: fails CLOSED (identity not counted as verified) instead of silently
    #: passing on non-emptiness alone.
    mcp_identity_trusted: bool = False
    #: connection_mcp_identity: ``(server, tool)`` Kiro Crew's own pi gate extension
    #: named in its nonce-bound envelope, from its registration table. Read ONLY by
    #: the Crew-owned Connection approval (``crew_oauth_proxy.connection_identity``);
    #: it never sets ``mcp_identity_trusted``, which other auto-approve gates read.
    connection_mcp_identity: tuple[str, str] | None = None
    #: mcp_identity_unreadable: the frame PRESENTED an MCP identity half the
    #: name bound refused (``tool_surface.mcp_identity_unreadable``) -- on the
    #: preceding tool_call frame (carried per scoped toolCallId) or on this
    #: permission frame's own ``mcpTool.identity``. Not the same as naming no
    #: identity: the call names a tool Crew cannot retain, so the exact per-tool
    #: deny that name is under cannot be checked, and every site that answers a
    #: permission request refuses it outright instead of judging it by title.
    mcp_identity_unreadable: bool = False
    #: mcp_identity_unreadable_reason: which check set ``mcp_identity_unreadable``,
    #: a key of ``deny_notice.UNREADABLE_IDENTITY_REASONS`` (the first that fired);
    #: empty when the identity is readable. The refusal names it in its log line,
    #: its audit row and the notice steered to the model.
    mcp_identity_unreadable_reason: str = ""
    #: kas_builtin_ids: this permission event was built for a member of
    #: ``ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL`` (KAS), so a bare built-in
    #: ``tool_name`` is a KAS id (``read_file``) that ``platform.tool_names``
    #: maps to its kiro-cli policy name. False on every other harness, whose
    #: bare ids the gate reads under their own name only.
    kas_builtin_ids: bool = False
    #: takes_rejection_reason: a person's reason for rejecting this request reaches
    #: the model. True only for a KAS request that offered a one-time Deny
    #: (``reject_once``): KAS reads ``_meta.kiro.rejectionReason`` on that answer
    #: and on no other. False everywhere else, so no surface asks for a reason
    #: the backend would drop.
    takes_rejection_reason: bool = False
    #: spec_granted_builtins: on a KAS session's OWN permission request (never a
    #: sub-session's), the built-ins the active agent's spec grants that the KAS
    #: policy keeps at ``ask`` (``AcpSessionHandle.kas_crew_answered``). Written by
    #: the session handle from the projection it registered, never from the
    #: frame. The gate's ``spec-builtin-grant`` tier reads it, after every deny
    #: tier and governance, and approves only a host-identified built-in it names.
    #: Empty everywhere else, which grants nothing.
    spec_granted_builtins: frozenset[str] = frozenset()
    #: spec_hook_held: on the same requests, the ``@server/tool`` grants a
    #: PreToolUse hook kept at ``ask`` (``AcpSessionHandle.kas_hook_held``), written
    #: the same way. The gate's ``batch-guard-grant`` row approves one only for a
    #: surface that says it fires the PreToolUse hooks on the request. Empty
    #: everywhere else, which grants nothing.
    spec_hook_held: frozenset[str] = frozenset()
    #: spec_granted_commands: on the same requests, the agent's
    #: ``toolsSettings.shell.allowedCommands`` as Python regexes
    #: (``AcpSessionHandle.kas_crew_answered_commands``), written the same way. The
    #: ``spec-builtin-grant`` tier approves a shell call whose recovered command
    #: fullmatches one. Empty everywhere else, which grants nothing.
    spec_granted_commands: tuple[str, ...] = ()
    #: spec_shell_allowlist: on the same requests, the only shell commands the
    #: agent's spec lets run when it sets ``toolsSettings.shell.denyByDefault``
    #: (``AcpSessionHandle.kas_spec_shell_allowlist`` on KAS,
    #: ``AcpClient._spec_shell_allowlist`` on claude); ``None`` when it does not.
    #: A restriction: the gate's ``spec-shell-allowlist`` tier refuses every other
    #: shell call.
    spec_shell_allowlist: tuple[str, ...] | None = None
    #: spec_write_allowlist: on the same requests, the only paths the agent's write
    #: tool may touch when its spec sets ``toolsSettings.fs_write.fallbackAction:
    #: "deny"``, as absolute globs (``AcpSessionHandle.kas_spec_write_allowlist`` on
    #: KAS, ``AcpClient._spec_write_allowlist`` on claude); ``None`` when it does not. A restriction: the gate's ``spec-write-allowlist``
    #: tier refuses every other file write.
    spec_write_allowlist: tuple[str, ...] | None = None
    #: spec_write_cwd: on the same requests, the session's own directory
    #: (``AcpSessionHandle._bound_cwd`` on KAS, ``AcpClient._spec_write_cwd`` on
    #: claude), which a relative write target names a path under, as the harness
    #: resolves it against its workspace root. ``""`` elsewhere: a
    #: relative target is then not covered.
    spec_write_cwd: str = ""
    #: spec_denied_grant: on the same requests, the grants the agent's spec gets only
    #: once Crew checks its ``deniedCommands`` / write ``deniedPaths``, with those
    #: denies (``AcpSessionHandle.kas_spec_denies``, a
    #: ``platform.spec_denied_grant.SpecDeniedGrant``); ``None`` everywhere else.
    spec_denied_grant: Any = None
    #: spec_unjudged_denies: on the same requests, a Bot worker's ``deniedCommands``
    #: entries neither KAS nor the gate can judge
    #: (``AcpSessionHandle.kas_spec_unjudged_denies``). The gate's
    #: ``spec-unjudged-denies`` tier then refuses a shell call that is not read-only.
    #: Empty everywhere else, which refuses nothing.
    spec_unjudged_denies: tuple[dict[str, Any] | str, ...] = ()
    #: spec_shell_readonly: on the same requests, whether the agent's spec sets
    #: ``autoAllowReadonly: true`` beside ``denyByDefault``
    #: (``AcpSessionHandle.kas_spec_shell_readonly``). The gate's
    #: ``spec-shell-allowlist`` tier then lets a read-only command past, for the
    #: read-only tier to answer. ``False`` everywhere else, which lifts nothing.
    spec_shell_readonly: bool = False
    #: spec_granted_paths: on the same requests, the agent's write ``allowedPaths``
    #: as absolute globs (``AcpSessionHandle.kas_crew_answered_paths``). The
    #: ``spec-builtin-grant`` tier approves a file write every target of which one
    #: covers. Empty everywhere else, which grants nothing.
    spec_granted_paths: tuple[str, ...] = ()
    #: spec_granted_read_paths: the same for the agent's read ``allowedPaths``
    #: (``AcpSessionHandle.kas_crew_answered_read_paths``), against the one target
    #: of a ``read_file``. Empty grants nothing.
    spec_granted_read_paths: tuple[str, ...] = ()
    #: spec_parent_limits: on a KAS sub-agent run's requests, the gate-only limits of
    #: each agent above it (``AcpSessionHandle.kas_parent_limits``). Only refuses.
    spec_parent_limits: tuple[Any, ...] = ()
    #: native_child_call: a permission request a native KAS sub-agent made under
    #: this session's own id, told apart by the tool-call id its
    #: ``agentSubtaskId`` frame recorded (``_is_native_child_call``), one the
    #: engine itself names a sub-agent on, or one naming no tool call at all.
    #: Unlike a foreign-session child it has no
    #: ``sub_session_id``, so this is what keeps the parent's in-session deny
    #: overrides (``dashboard.deny_override``) away from it.
    native_child_call: bool = False
    #: requesting_subagent: the sub-agent a KAS request names as its asker
    #: (``_meta.kiro.requester.subagent.agentName``), for the card to show. Display only.
    requesting_subagent: str = ""
    #: child_calls_marked: the transport that built this request reads a backend
    #: whose sub-agent calls it is proven to tell apart
    #: (``security.deny_waiver.child_calls_marked``), so ``native_child_call`` and
    #: ``sub_session_id`` can be trusted to be set on a child's call. False by
    #: default and for every other backend (codex included): the dashboard then
    #: offers no deny override and applies no session waiver.
    child_calls_marked: bool = False
    #: KAS ``_meta.kiro.autoApproval.by`` (``classifier``/``preset``) on a request, else ``""``.
    kas_auto_approval: str = ""
    # Canonical, NON-model-authored tool identity from adapter-authored
    # ``_meta.kiro`` or ``_meta.goose`` (see ``_dispatch._kiro_tool_name``).
    # ``title`` is LLM-authored prose — for shell tools ``select_tool_title``
    # even prefers the model's ``description`` — so a security gate MUST key on
    # these, never on ``title``. ``mcp_server_name`` is populated ONLY for
    # MCP-served tools (empty for built-ins/shell), so a non-empty value is the
    # trusted signal "a real MCP tool call" rather than a forged shell result.
    # Empty when the backend emits neither trusted harness channel (fail-closed:
    # callers that gate on these get no match).
    tool_name: str = ""
    mcp_server_name: str = ""
    #: The tool id a harness states on a ``session/request_permission`` in
    #: ``_meta.kiro.toolId`` (KAS: ``run_command`` for a shell command). Set only
    #: on a permission event, and only from that engine-written field, never from
    #: the title or the model's arguments. Empty when the frame carries none.
    harness_tool_id: str = ""
    #: KAS said this request is an organisation's ``ask``: its ``_meta.kiro.consent``
    #: names a ``matchedRule`` of effect ``ask`` under scope ``organization`` or
    #: ``administration`` (``permission_requests.kas_managed_ask``). Engine-written,
    #: like ``harness_tool_id``; False on every other harness.
    kas_managed_ask: bool = False
    #: The kiro-cli read built-in (``fs_read``, ``web_fetch``, ...) a claude
    #: permission request is for, mapped from the ``_meta.claudeCode.toolName``
    #: claude-agent-acp stamped on the preceding ``tool_call`` frame. Set only on
    #: a permission event and only from that cached stamp; empty on every other
    #: backend and for every other tool.
    harness_builtin_tool: str = ""
    #: The DeepSeek Harness tool a permission request is for (``read``, ``bash``),
    #: as the preceding ``tool_call`` frame stated it in ``title``. Set only on a
    #: deepseek permission event, only from that cached name, and empty when a
    #: second ``tool_call`` frame named the same id differently in the turn; empty
    #: on every other backend.
    deepseek_tool_name: str = ""
    #: claude-agent-acp's own ``_meta.claudeCode.toolName`` on a claude ``tool_call``
    #: frame, when it names an MCP tool (``mcp__<server>__<tool>``); empty for a
    #: built-in and on every other backend. Adapter-authored, never the title.
    #: Read by ``ToolCallState.identity_of`` alone, for Crew's own server.
    claude_mcp_tool_name: str = ""
    #: Why a DeepSeek Harness READ_ONLY turn refuses this request outright: its
    #: launch did not prove stock dsh registers the read tools. Set only on a
    #: deepseek permission event; empty once proved and on every other backend.
    deepseek_read_only_issue: str = ""
    #: Why a Side Chat READ_ONLY turn refuses this request before any gate tier
    #: could approve it. Set only on a Strands side session's event, for every call
    #: that is not the harness's own proven file read; empty everywhere else.
    side_read_only_refusal: str = ""
    # Diff content block fields — authoritative before/after text from kiro-cli
    # for write tools. Used by chat_runner to derive the "before" snapshot
    # without a racy disk read (the write has already landed by the time the
    # event is processed). ``diff_old_text`` is None when no diff block was
    # present (fallback to disk read); empty string means "file was created"
    # (no previous content). ``diff_path`` is the path from the content block.
    diff_old_text: str | None = None
    diff_path: str = ""
    #: The argument naming a ``read`` call's file, on a harness whose read tool has one
    #: (``acp.read_path_arg``); empty everywhere else.
    read_path_arg: str = ""
    #: The typed status carried by an ``EVENT_STRUCTURED_STATUS`` event, and
    #: attached to a tool-stall ``EVENT_COMPLETE`` when the watchdog classified
    #: the stall (``wait_reason=waiting_input``, ``safe_retry``). ``None`` on
    #: every other event. Populated ONLY by the execution layer — never from a
    #: text chunk — so a consumer may trust ``wait_reason`` without re-checking
    #: provenance.
    status: "StructuredStatus | None" = None

    @property
    def shell_command(self) -> str | None:
        """The raw shell command for a shell tool call, else None.

        ``title`` for a shell tool may be an LLM-authored ``description``
        rather than the literal command (``select_tool_title`` prefers
        ``description``), so security gates must evaluate THIS instead of the
        title. Returns None for non-shell tools or when no command can be
        recovered — in the latter case the caller must fall back to
        deny-by-default (``is_shell`` with an unrecoverable command must NOT be
        gated on the untrusted title alone; see ``HookManager.on_tool_call``).

        The command is recovered from two shapes because different event kinds
        populate different fields:
        - ``raw_tool_params`` dict (tool_call / tool_call_update events), or
        - ``tool_input`` JSON string (permission_request events, where the ACP
          ``toolCall`` params are resolved into ``tool_input`` and
          ``raw_tool_params`` is NOT set — this is the dashboard's primary
          gate path, so the fallback is load-bearing, not a nicety).

        Two parameter shapes are recognized within each source:
        - Bash-style: a literal ``command`` string — returned verbatim.
        - Structured AWS CLI (kiro-cli ``use_aws``): ``service_name`` +
          ``operation_name`` (+ ``parameters``/``positional_args``). kiro-cli
          reports ``use_aws`` with the shell tool kind, so without this shape
          the deny-by-default backstop in ``HookManager.on_tool_call`` rejects
          EVERY ``use_aws`` call ("shell command could not be verified"), which
          breaks SSM outright for kiro-backend users. The
          structured fields are the ground truth of what executes (kiro-cli
          builds the CLI invocation from them, never from the display title),
          so synthesizing ``aws <service> <operation> …`` gives the gate real
          bytes to evaluate: destructive subcommands still match the built-in
          deny globs (``*delete-stack*``), and shell payloads embedded in
          parameters (e.g. ``ssm send-command`` ``commands``) are scanned by
          the sensitive-path / exfiltration checks via the serialized tail.
        """
        if not self.is_shell:
            return None
        if isinstance(self.raw_tool_params, dict):
            cmd = _command_from_tool_params(self.raw_tool_params)
            if cmd:
                return cmd
        # Fallback: recover the command from the tool_input JSON payload.
        if self.tool_input:
            try:
                parsed = json.loads(self.tool_input)
            except (ValueError, TypeError):
                return None
            if isinstance(parsed, dict):
                cmd = _command_from_tool_params(parsed)
                if cmd:
                    return cmd
        return None

    @property
    def path_scope_trusted(self) -> bool:
        """True when a file grant may be keyed on this event's tool and path.

        A path grant (``trust_patterns.path_trust_target``) binds a built-in tool
        name to the path in its arguments, so both must come from the harness's
        own ``tool_call`` frame: the params from the cache (``raw_params_trusted``,
        never the permission payload's inline copy), the built-in identity from the
        cache (``mcp_identity_trusted`` with no server), and a resolved not-shell
        classification.
        """
        return (
            self.raw_params_trusted
            and self.mcp_identity_trusted
            and self.shell_classified
            and not self.is_shell
            and not self.mcp_server_name
            and isinstance(self.raw_tool_params, dict)
        )

    @property
    def child_low_fidelity(self) -> bool:
        """True for a backend-subagent event whose SECURITY context is absent.

        Gates every auto-approve path for runtime-routed child permission
        requests. ``tool_input`` alone is NOT fidelity: an edit refinement can
        cache a rendered diff string without ``raw_tool_params``, leaving the
        path-scope checks blind while a truthy ``tool_input`` suggests
        otherwise. Nor is a bare ``raw_tool_params`` dict: the permission
        frame's inline ``toolCall.input`` fallback is agent-authored, and a
        shell-cache MISS defaults ``is_shell`` to False — trusting either
        would let a benign inline dict on a shell tool masquerade as full
        context. Fidelity therefore requires PROVENANCE: params resolved from
        the tool_call cache (``raw_params_trusted``), a resolved shell
        classification (``shell_classified``), and — for a shell tool — a
        recoverable command string. Non-child events are never low-fidelity
        (their caches are slot-owned and complete by construction).
        """
        if not self.sub_session_id:
            return False
        if not self.raw_params_trusted or not isinstance(self.raw_tool_params, dict):
            return True
        if not self.shell_classified:
            return True
        if self.is_shell and not self.shell_command:
            return True
        return False

    @property
    def child_mcp_identity_trusted(self) -> bool:
        """True for a child MCP event whose IDENTITY is verified even when its
        arguments are not.

        ``child_low_fidelity`` conflates two independent provenances: the tool's
        identity and its arguments. A remote (HTTP) MCP server's ``tool_call``
        frame legitimately streams an empty ``rawInput``, so the params cache
        stays empty and every such child permission request is low-fidelity —
        yet the ``_meta.kiro`` server/tool identity from that same frame DID
        reach the caches and is non-model-authored. This property isolates that
        verified-identity half so two kinds of grant can honor it: UNCONDITIONAL
        grant paths — ones whose approve decision consumes no agent-authored
        event data (session trust-all, global YOLO, ``parent_policy=auto``,
        per-source auto-approve) — and IDENTITY-KEYED matching paths, whose
        matched input is this same verified identity and nothing else (the
        TrustDropdown's non-shell grant via ``approval_command``, the hook
        gate's app-own-server grant, and an ``auto_approve_tools`` pattern
        matched against ``@server/tool`` — the hook reports these with
        ``ToolHookResult.identity_grant``). Every matching path whose input the
        agent CAN author — the title, the payload's ``kind``, inline params,
        trust-reads over a command — stays gated on the composite
        ``child_low_fidelity``: a forged title must never satisfy them.

        Requirements, each fail-closed on its cache: a child origin
        (``sub_session_id``), no RESOLVED shell classification to the contrary
        (``not is_shell`` — a frame whose ``kind`` resolved to execute cached
        True, and its deny gates need the command bytes this event lacks; the
        kiro-cli transport identity must never waive that. The one exception
        is not a waiver but a different classification: codex-acp emits its
        MCP calls through its shell builder, so a frame carrying the
        adapter-authored ``_meta.is_mcp_tool_call`` marker is classified as
        MCP by ``_dispatch.classify_tool_call`` and never caches shell in the
        first place — its ``server``/``tool`` pair is what the adapter
        resolved, not model text), the canonical
        ``mcp_server_name`` + ``tool_name`` pair recovered from the tool_call
        cache (empty on a miss, and populated only for genuinely MCP-served
        tools — a host shell/builtin can never carry a server name), and the
        explicit ``mcp_identity_trusted`` provenance flag set by the trusted
        population sites — non-emptiness alone is NOT proof of provenance, so
        an identity pair written by any future inline/agent-authored fallback
        stays untrusted until that site earns the flag.

        ``shell_classified`` is deliberately NOT required: a backend may omit
        ``kind`` on its MCP tool_call frames, leaving the shell cache
        unwritten. The trusted transport identity is itself proof the call is
        MCP-served and therefore not a host shell command — but that proof
        stays confined to THIS identity-only property. Minting a resolved
        ``shell_classified`` from it instead would flip ``child_low_fidelity``
        to False and un-gate the content-matching auto-approve paths, letting
        a kindless mutating call with a read-looking, agent-authored title
        auto-approve without a prompt. A non-child event returns False:
        parents never need the split.
        """
        return bool(
            self.sub_session_id
            and not self.is_shell
            and self.mcp_identity_trusted
            and self.mcp_server_name
            and self.tool_name
        )

    @property
    def child_unconditional_grant_eligible(self) -> bool:
        """True when an UNCONDITIONAL grant path may honor this event.

        An unconditional grant is one whose approve decision consumes no
        agent-authored event data: session trust-all, global YOLO / the
        ``--approval yolo`` override, ``parent_policy=auto``, per-source
        auto-approve. Such a grant is eligible when the event has full
        fidelity (``not child_low_fidelity``) OR its canonical MCP identity is
        verified (``child_mcp_identity_trusted``) — for the latter only the
        ARGUMENTS remain unverified, which the grant never reads (the same
        blindness the interactive card has; the identity split changes WHO
        approves, not what any gate can scan). Matching paths whose input the
        agent can author — the title, the payload's ``kind``, inline params,
        trust-reads over a command, the 'reads' classification — must stay
        gated on the composite ``child_low_fidelity`` instead: a forged title
        must never satisfy them. A matching path keyed on the verified identity
        alone (see ``child_mcp_identity_trusted``) may read this property too:
        the dashboard's TrustDropdown match gates on it, because its key is that
        identity and the admission condition is this same boolean. Non-child
        events are always eligible (never low-fidelity).
        """
        return not self.child_low_fidelity or self.child_mcp_identity_trusted


# The import path callers use, and the module ``typing.get_type_hints`` reads the string
# annotations in: ``types.py`` binds the two names this module imports only for type checks.
AcpEvent.__module__ = "kiro_crew.acp.types"
