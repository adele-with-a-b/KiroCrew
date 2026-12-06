"""One switch for every Crew Mode chat: move every Crew Mode root onto the configured
conductor when ``agent.crew_mode_agent`` changes, or when an update ships a new default.

``agent.crew_mode_agent`` is the one place that names the conductor
(``kiro_crew.crew_mode``). The name last applied is kept in
``<data home>/crew-mode-conductor.json``; when the effective name differs from it (the
key was edited, or an update changed the shipped default), every Crew Mode root, new
and old, is switched onto the new conductor through the ordinary agent switch
(``switch_slot_agent`` with the migration caller, the one switch the Crew Mode lock
lets through). A root that is busy is left for its next idle point and retried; a
turn is never cut. The work ledger is keyed on the session, not the agent, so the new
conductor reads the same items. Each switch writes one audit line
(``crew_mode.migrate``). With no file yet (the first start with this code) the
current name is recorded and nothing moves: the existing roots stay on the conductor
they run, and are Crew Mode there. A file that exists but cannot be read records
nothing and moves nothing; the pass logs one warning and reads it again on every retry.

A root on an agent ``agent.crew_mode_extra_agents`` names is the one root no pass
moves: that setting says the chat runs Crew Mode on its own agent, so it is left where
it is and does not hold the recorded name back -- its key leaves :data:`_pending` and
:data:`_failed`, so the recorded name still advances past it. That exemption is the
SETTING's, not a verdict's, and it holds whatever a usability check currently answers:
a move is irreversible, because the agent switch locks the root it lands on, so a
half-written agent file at a restart must never cost the person the chat they run
Crew Mode in.

That setting is only as good as the config read it came from, and the two readings of
an empty one -- the person emptied it, or the file did not parse -- are the same empty
tuple to every reader. So a pass whose read failed (``config.json`` or
``config.local.json`` present but unparseable, or a discarded ``agent`` section) moves
NO root and records nothing at all, and is asked again on the next pass
(:func:`_config_unread`). At a boot there is no previous snapshot to keep, so a torn
``config.json`` is adopted as DEFAULTS and without that hold-off the exemption would
read as "no name is named". It holds the ordinary roots back too: under a torn config
they stay on the conductor they run, instead of moving onto the default conductor and
back after the repair.

Each pass checks which of those names can run Crew Mode at all, with the check a
configured name meets (:func:`check_extra_agents`, :func:`_usable`), and records the
answer in memory for ``crew_mode.conductor_agents``. A check answers one of three
ways: usable (the name resolves as an agent template), a definite no (an invalid name,
or one no template carries), or undecided -- an answer in :data:`UNDECIDED`: a config
read that raised, a resolve that raised, or a check that outran
:data:`CHECK_TIMEOUT_SECS`. Only a definite no is recorded as a no. An undecided check
records NOTHING, so the name is a conductor for no new decision and the next pass asks
again.

The same start pass learns existing conductor sessions on load: every closed root
found in saved session metadata is recorded as a known root
(``crew_mode.note_roots``), so its workers stay out of the person's lists and History.
It writes no stamp: a live root that runs a conductor but carries no Crew Mode stamp
is Crew Mode by its template alone (:func:`on_start`). Nothing is deleted, filed or
moved by that pass.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The file under the data home that records the conductor last applied.
STATE_FILENAME = "crew-mode-conductor.json"

#: Seconds between retries of roots that were busy when a migration ran.
RETRY_SECS = 15.0

#: The answers :func:`_usable` gives when the check got no answer at all, each mapped
#: to what the CONFIGURED conductor's rule makes of it: a config read that raised says
#: nothing about the name, so the one name every Crew Mode chat switches to stays
#: usable there (the config watcher had just loaded that file, and the switch itself
#: re-validates the name); a resolve that raised is a failure of that name, so the
#: configured name is held unusable and the conductor last applied stays in force. For
#: an ``agent.crew_mode_extra_agents`` name every key here means the same thing --
#: nothing is recorded and the next pass asks again (:func:`check_extra_agents`).
UNDECIDED: Final[dict[str, str]] = {
    "config_unreadable": "",
    "agent_unresolved": "agent_unresolved",
}

#: Seconds one ``agent.crew_mode_extra_agents`` name's usability check may take before
#: the pass stops waiting and leaves it undecided. The gateway awaits that pass before
#: it accepts a request, so an unbounded wait would hold the socket closed on one
#: stuck read. A check is a ``KiroCrewConfig.load`` plus a resolve of the name against
#: the materialized agents snapshot, and the resolve SCANS the agents folder itself
#: whenever this process has not built that snapshot yet, a name no template carries
#: included.
#:
#: The number comes from what that costs on the author's own macOS host, measured
#: against a throwaway data home: 591 ms for the very first check of a process (its
#: imports and the first rescan of a cold home) and 0.2 to 2.7 ms for each one after
#: it. The bound is roughly eight times the cold call and three orders of magnitude
#: above a warm one. Every one of those runs answered ``agent_not_found``: a throwaway
#: data home carries no agent spec until a gateway boot has written one, so what they
#: did not time is a check that RESOLVES. That path is not a lookup in an already-built
#: snapshot either -- off the loop with a cold snapshot it scans the agents folder
#: itself (``loader_snapshots._materialized_kiro_agent``'s lazy build), on a home that
#: does hold specs. Nothing here says how long that takes.
#:
#: The thread the check runs on is not killed when the wait ends: it keeps reading, and
#: nothing records its answer. The name is held in :data:`_in_flight` until it returns,
#: so a pass every :data:`RETRY_SECS` cannot park a second read of the same name behind
#: the first in the shared default executor; the next pass after it returns asks again.
CHECK_TIMEOUT_SECS: Final[float] = 5.0

#: The ``agent.crew_mode_extra_agents`` names whose :func:`_usable` read is on a worker
#: thread right now. A wait that ended on :data:`CHECK_TIMEOUT_SECS` cannot interrupt a
#: blocking read, so without this each pass would park another thread for a name whose
#: read is stuck, and after a few minutes every ``asyncio.to_thread`` in the gateway
#: would queue behind them. The name is dropped by the thread itself when the read
#: ends, heard or not (:func:`_check`).
_in_flight: set[str] = set()

#: Root slot keys still owed a move onto the configured conductor: every root not on
#: it when a migration starts, so a cancel before a root is visited still leaves it
#: owed, and every root a retryable refusal sent back.
_pending: set[str] = set()

#: ``{root slot key: refusal code}`` for roots a permanent refusal kept off the
#: target. They are not retried by the idle loop; a config change or a restart tries
#: them again. While any is here the recorded name is not advanced.
_failed: dict[str, str] = {}

#: Refusals that clear on their own once the root is idle again: a turn, attached
#: subagents (a conductor between turns), a binding that moved mid-switch, a
#: metadata write that failed.
#: ``crew_mode_locked`` too: the configured name moved on while this pass ran, so
#: the task that owns the new name moves the root, and no notice is owed.
RETRYABLE: frozenset[str] = frozenset(
    {
        "turn_in_flight",
        "slot_subagents_running",
        "session_rebound",
        "history_unavailable",
        "crew_mode_locked",
    }
)

#: One migration at a time: the config watcher, the idle retry loop and the start
#: pass all call :func:`migrate`, and two of them on one idle root would reset its
#: fresh conductor session twice.
_lock: asyncio.Lock | None = None


def _migration_lock() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def _state_path() -> Any:
    from kiro_crew.config.paths import data_home

    return data_home() / STATE_FILENAME


class AppliedUnreadable(Exception):
    """The state file exists but names no conductor this pass can read."""


#: Set once the unreadable state file has been logged, so the retry loop's pass every
#: :data:`RETRY_SECS` does not repeat the warning; a readable file clears it.
_unreadable_logged = False


def read_applied() -> str | None:
    """The conductor last applied, or ``None`` when no state file exists. BLOCKING.

    Only a missing file is a first start. A file that cannot be read, does not parse,
    or names no conductor raises :class:`AppliedUnreadable`: its recorded name is
    unknown, not absent, and recording the current name over it would mark every
    root as moved. One leading UTF-8 byte-order mark is read as part of the encoding.
    """
    from kiro_crew.user_json import loads_user_json

    path = _state_path()
    try:
        raw = loads_user_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        # A symlink whose target is gone is an entry that exists, not a first start.
        if not os.path.lexists(path):
            return None
        raise AppliedUnreadable(f"{path}: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise AppliedUnreadable(f"{path}: {exc}") from exc
    value = raw.get("applied") if isinstance(raw, dict) else None
    if not isinstance(value, str) or not value:
        raise AppliedUnreadable(f"{path}: no conductor name under 'applied'")
    return value


def write_applied(agent: str) -> None:
    """Record *agent* as the conductor every root has been moved onto. BLOCKING."""
    from kiro_crew.atomic_write import atomic_write

    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps({"applied": agent}) + "\n", mode=0o600)


#: Set once a pass has held off because the config read behind the settings failed, so
#: the retry loop's pass every :data:`RETRY_SECS` does not repeat the warning. A pass
#: that reads the settings clears it, so a later tear is reported again. Bounded the
#: way :data:`_unreadable_logged` bounds the state file's warning.
_degraded_logged = False


def _config_unread() -> bool:
    """Whether this pass must hold off because the config read failed, logged once.

    ``crew_mode.config_read_degraded`` asks THIS read's own flags -- a ``config.json``
    or ``config.local.json`` present but unparseable, a discarded ``agent`` section --
    and never the degradation the loader keeps for the life of the process, so a
    repaired file lets the next pass run with no restart.

    Why a pass holds off at all: every rule below reads those settings. A
    ``config.json`` that does not parse at a boot, where there is no previous snapshot
    to keep, is adopted as DEFAULTS (``config.live._keep_last_valid``), so
    ``agent.crew_mode_extra_agents`` reads empty, :func:`_exempt` exempts nothing, and
    the one root that setting protects is moved onto the default conductor and locked
    there. That is the loss the exemption exists to prevent, with ``config.json`` in
    place of the agent file. An emptied setting and a failed read are the same empty
    tuple to every reader here, so the only way to tell them apart is to ask whether
    the read worked. The cost of holding off is one pass of delay for every root, the
    ordinary ones included: they stay on the conductor they run until the file reads
    again, instead of moving to the default conductor and back after the repair.
    """
    global _degraded_logged
    from kiro_crew import crew_mode

    if not crew_mode.config_read_degraded():
        _degraded_logged = False
        return False
    if not _degraded_logged:
        _degraded_logged = True
        logger.warning(
            "crew mode: the config could not be read, so agent.crew_mode_agent and "
            "agent.crew_mode_extra_agents are unknown; Crew Mode chats stay on the "
            "agents they run and nothing is recorded until it can be read (checked "
            "again every %.0fs)",
            RETRY_SECS,
        )
    return True


def _exempt(state: Any) -> set[str]:
    """Slot keys of the live Crew Mode roots no pass may move.

    A root whose agent, or whose Crew Mode stamp, is a name
    ``agent.crew_mode_extra_agents`` carries: that setting says the chat runs Crew Mode
    on its own agent. The exemption is that SETTING's, so it holds in every state a
    usability check can be in -- usable, a definite no, or undecided. A move cannot be
    undone (the agent switch locks the root it lands on), so an agent file that is
    half-written at the moment of a restart must not cost the person their lead chat;
    the cost of the other reading is one chat on the configured conductor instead,
    which the switch there would refuse to move back. Adding or removing a name takes
    effect at the next pass, with no restart: the setting is read here, not a verdict.
    """
    from kiro_crew import crew_mode

    names = set(crew_mode.configured_extra_agents())
    if not names:
        return set()
    return {
        s.key
        for s in list(state._slots.values())
        if crew_mode.slot_is_crew_mode_root(s)
        and (
            str(getattr(s, "agent", "") or "") in names
            or str(getattr(s, crew_mode.STAMP_FIELD, "") or "") in names
        )
    }


def _roots(state: Any) -> list[Any]:
    """Every live Crew Mode root this migration may move onto the configured conductor:
    every one of them but the roots the setting exempts (:func:`_exempt`)."""
    from kiro_crew import crew_mode

    exempt = _exempt(state)
    return [
        s
        for s in list(state._slots.values())
        if crew_mode.slot_is_crew_mode_root(s) and s.key not in exempt
    ]


def _busy(slot: Any) -> bool:
    return bool(getattr(slot, "running", False) or getattr(slot, "turn_running", False))


def _audit(slot_key: str, before: str, after: str, outcome: str, error: str = "") -> None:
    from kiro_crew.sel import sel

    try:
        sel().log_api_access(
            caller="crew_mode_migration",
            operation="crew_mode.migrate",
            outcome=outcome,
            source="dashboard",
            resources=f"slot={slot_key} from={before} to={after}",
            error=error,
        )
    except Exception:
        logger.debug("crew mode migration audit failed", exc_info=True)


def _notify(state: Any, title: str, body: str) -> None:
    try:
        state.notify("agent", title, body)
    except Exception:
        logger.debug("crew mode migration notice failed", exc_info=True)


def _usable(target: str) -> str:
    """``""`` when *target* can run Crew Mode, else why it cannot. BLOCKING (config read).

    It must name an agent template that resolves in the ``template`` namespace, the
    one the migration's switch names: a Crew Mode root runs a conductor template,
    never a crewmate, and a name that is only a crewmate's does not resolve there. A
    crewmate that shares its name with an installed template (an upgraded install
    can keep such an entry) does not make the template unusable.

    Two of the answers are in :data:`UNDECIDED`: the check got no answer, and the
    caller decides what that is worth. For a configured extra it is worth nothing and
    no verdict is recorded; for ``agent.crew_mode_agent`` that mapping is the rule
    stated on :data:`UNDECIDED`.
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.loader_agents import resolve_agent_bindings
    from kiro_crew.config.loader_snapshots import refresh_materialized_agents
    from kiro_crew.validation_parts.input_bounds import is_registered_agent_name

    if not is_registered_agent_name(target):
        return "invalid_agent_name"
    try:
        cfg = KiroCrewConfig.load()
    except Exception:
        # Nothing was learned about the name: a read that raised is the FILE's
        # failure, not this name's (see ``UNDECIDED``).
        return "config_unreadable"
    try:
        bindings = resolve_agent_bindings(
            cfg, target, None, validate_memory_files=False, selection_kind="template"
        )
        if not bindings.requested_resolved:
            # The snapshot may lack a template whose file is on disk.
            refresh_materialized_agents()
            bindings = resolve_agent_bindings(
                cfg, target, None, validate_memory_files=False, selection_kind="template"
            )
    except Exception:
        return "agent_unresolved"
    return "" if bindings.requested_resolved else "agent_not_found"


def _check(name: str) -> str:
    """:func:`_usable` for *name*, dropping its in-flight mark when the read ends. BLOCKING.

    The drop belongs to the thread, not to the waiter: a wait that ended on
    :data:`CHECK_TIMEOUT_SECS` leaves this call reading, and the mark must stand until
    it really returns (:data:`_in_flight`). The set is written only here and in
    :func:`check_extra_agents`, one name at a time, and ``discard`` cannot fail.
    """
    try:
        return _usable(name)
    finally:
        _in_flight.discard(name)


def _abandoned(check: "asyncio.Future[str]") -> None:
    """Read the outcome of a check the pass stopped waiting for.

    Nobody holds its result or its failure once :data:`CHECK_TIMEOUT_SECS` has passed,
    and an exception no one retrieves is reported by the loop at shutdown. The
    in-flight mark is dropped by the read itself (:func:`_check`), not here.
    """
    if not check.cancelled():
        check.exception()


async def check_extra_agents(cfg: Any = None) -> None:
    """Record which ``agent.crew_mode_extra_agents`` names can run Crew Mode.

    The check a configured name meets (:func:`_usable`), run off the loop for each
    configured extra no check has resolved yet, and recorded in memory
    (``crew_mode.note_extra_agents``) because the readers of
    ``crew_mode.conductor_agents`` can load no config. A name already found usable is
    not read again; one that is no agent template is asked on every pass, so a template
    installed later is picked up without a config edit, as a configured name is. A name
    that stays unusable is left out of Crew Mode and said only to the debug log: it
    names no chat, so there is nothing for a person to do about it beyond the setting
    they typed. Never raises.

    A check that answers neither yes nor no records NOTHING for that name, so it is a
    conductor for no new decision and the next pass asks again: an answer in
    :data:`UNDECIDED` (the config read raised, the resolve raised), a check that
    raised, and a check that outran :data:`CHECK_TIMEOUT_SECS`. The bound is what
    keeps a stuck read off the boot path, where this is awaited before the gateway
    accepts a request; it is logged at warning level because a check that slow is a
    fault of the host, not of the setting, and the chats of that boot carry no stamp
    until a later pass answers. Such a read is still running when the wait ends, so
    every pass skips that name until it returns (:data:`_in_flight`): a read that is
    stuck costs one worker thread, not one more on every pass. The migration's own
    exemption does not rest on any of this: a root on a name the setting carries stays
    where it is in all three states (:func:`_exempt`).

    *cfg* is the config to read the setting from, for a caller that holds one before
    the live config watcher is armed: the gateway awaits this once before it accepts a
    request (``dashboard/server.py``), and at that point the watcher's snapshot is
    still empty, so a pass that read only the snapshot would find no name to check and
    leave the first chats of the boot unstamped. Every later pass passes nothing and
    reads the snapshot, which is current by then.
    """
    from kiro_crew import crew_mode

    verdicts: dict[str, bool] = {}
    for name in crew_mode.extra_agents_to_check(cfg):
        if name in _in_flight:
            logger.debug(
                "crew mode: an earlier pass's usability check for "
                "agent.crew_mode_extra_agents name %r is still reading; this pass "
                "parks none and records nothing for it",
                name,
            )
            continue
        _in_flight.add(name)
        # ``wait``, not ``wait_for``: the thread outlives the wait either way, because
        # nothing can interrupt a blocking read, and ``wait`` ends without cancelling
        # the task that still owns that thread. The mark is dropped by the read itself
        # (:func:`_check`), so the next pass skips the name until it has returned.
        check = asyncio.ensure_future(asyncio.to_thread(_check, name))
        answered, _unheard = await asyncio.wait({check}, timeout=CHECK_TIMEOUT_SECS)
        if not answered:
            check.add_done_callback(_abandoned)
            logger.warning(
                "crew mode: the usability check for agent.crew_mode_extra_agents name "
                "%r did not answer within %.0fs; it runs no Crew Mode until a later "
                "pass answers, and chats started on it meanwhile are ordinary chats",
                name,
                CHECK_TIMEOUT_SECS,
            )
            continue
        try:
            why = check.result()
        except Exception:
            logger.debug("crew mode: extra agent %r not checked", name, exc_info=True)
            continue
        if why in UNDECIDED:
            logger.debug(
                "crew mode: the usability check for agent.crew_mode_extra_agents name "
                "%r got no answer (%s); the next pass asks again",
                name,
                why,
            )
            continue
        if why:
            logger.debug(
                "crew mode: agent.crew_mode_extra_agents names %r, which cannot run "
                "Crew Mode (%s); chats on it are ordinary chats",
                name,
                why,
            )
        verdicts[name] = not why
    crew_mode.note_extra_agents(verdicts, cfg)


async def _move(state: Any, slot: Any, target: str) -> str:
    """Switch one idle root onto *target*.

    ``"ok"`` when it is there (or already was), ``"retry"`` when it is busy or a
    refusal that clears on its own came back, else the permanent refusal code.
    """
    from kiro_crew.dashboard.chat_handlers import (
        SlotAgentSwitchCaller,
        agent_switch_outcome,
        switch_slot_agent,
    )

    if slot.agent == target:
        return "ok"
    if _busy(slot):
        return "retry"
    before = str(slot.agent or "")
    resp = await switch_slot_agent(
        state, slot, slot.key, target, "template", SlotAgentSwitchCaller.for_crew_mode_migration()
    )
    ok, body = agent_switch_outcome(resp)
    if ok:
        _audit(slot.key, before, target, "ok")
        try:
            state.push_slots_update()
        except Exception:
            logger.debug("crew mode migration: push_slots_update failed", exc_info=True)
        return "ok"
    code = str(body.get("code") or body.get("error") or resp.status)
    if code in RETRYABLE:
        return "retry"
    _audit(slot.key, before, target, "error", code)
    logger.warning("crew mode migration: %s not moved onto %s (%s)", slot.key, target, code)
    return code or "error"


async def migrate(
    state: Any, target: str | None = None, *, retry_failed: bool = True
) -> dict[str, list[str]]:
    """Move every live Crew Mode root onto *target* (default: the configured one).

    Every root but one the ``agent.crew_mode_extra_agents`` setting exempts, which
    stays on its own agent and is owed nothing (:func:`_exempt`, :func:`_roots`).

    Idle roots move now; busy ones, and ones a refusal that clears on its own sent
    back, stay in :func:`pending` for the retry loop. A permanent refusal is
    audited, named in one dashboard notice and kept in :func:`failed`; the idle loop
    skips those (*retry_failed* False). Returns ``{"moved": [...], "pending":
    [...]}``. The recorded name is advanced only when every live root is on
    *target*, so a restart before then migrates the rest.

    A pass whose config read failed moves no root and records nothing, and leaves both
    sets as it found them (:func:`_config_unread`).
    """
    from kiro_crew import crew_mode

    async with _migration_lock():
        if _config_unread():
            # The names this pass would act on are not what the file names now
            # (:func:`_config_unread`: the shipped defaults at a boot, the last good
            # read's values under a live tear, and the ``agent`` section's defaults on
            # a live reload whose files parse but whose ``agent`` section was
            # discarded), so no root moves, no verdict is recorded, nothing is owed
            # that was not owed before. The retry loop asks again.
            return {"moved": [], "pending": sorted(_pending)}
        target = target or crew_mode.crew_mode_agent()
        roots = _roots(state)
        if retry_failed:
            _failed.clear()
        # A root the setting exempts is owed nothing, so it leaves both sets. A root
        # that was pending or refused BEFORE its agent was named there would otherwise
        # keep the recorded name back for good: ``write_applied`` would never run and
        # every pass would re-enter this one, until a restart.
        exempt = _exempt(state)
        _pending.difference_update(exempt)
        for key in exempt:
            _failed.pop(key, None)
        # Every root not on the target is owed the move BEFORE any await, so a
        # cancel part-way through still leaves the unvisited ones owed.
        _pending.update(s.key for s in roots if s.agent != target and s.key not in _failed)
        moved: list[str] = []
        newly_failed: dict[str, str] = {}
        for slot in roots:
            if slot.agent == target:
                _pending.discard(slot.key)
                _failed.pop(slot.key, None)
                continue
            if slot.key in _failed:
                continue
            if crew_mode.crew_mode_agent() != target:
                # The configured name changed mid-pass: stop here. The roots not
                # visited stay pending for the task that owns the new name.
                break
            before = slot.agent
            outcome = await _move(state, slot, target)
            if outcome == "ok":
                _pending.discard(slot.key)
                if slot.agent != before:
                    moved.append(slot.key)
            elif outcome == "retry":
                _pending.add(slot.key)
            else:
                _pending.discard(slot.key)
                _failed[slot.key] = outcome
                newly_failed[slot.key] = outcome
        live = {s.key for s in list(state._slots.values())}
        _pending.intersection_update(live)
        for key in [k for k in _failed if k not in live]:
            _failed.pop(key, None)
        if newly_failed:
            names = ", ".join(f"{k} ({c})" for k, c in sorted(newly_failed.items()))
            _notify(
                state,
                "A conductor mode chat did not move",
                f"These chats stay on their own agent instead of {target}: {names}. "
                "Kiro Crew tries again after the next config change or restart.",
            )
        if (
            not _pending
            and not _failed
            and _slots_restored(state)
            and all(s.agent == target for s in _roots(state))
        ):
            await asyncio.to_thread(write_applied, target)
        return {"moved": moved, "pending": sorted(_pending)}


def _lineage_ready() -> bool:
    """Whether the root rule can read the session tree's lineage, or never will.

    True once :func:`kiro_crew.crew_mode.lineage_is_settled`, and true with the crew
    log off, where no seed will ever land. False while the crew log records but its
    projection is still seeding (or a failed seed awaits its retry): then the root rule
    falls back to the birth stamps, and an adopted worker, whose stamps are empty, would
    read as a root and be moved. Never raises.
    """
    try:
        from kiro_crew.crew_log import emit as crew_log_emit

        if not crew_log_emit.enabled():
            return True
    except Exception:
        return True
    from kiro_crew import crew_mode

    return crew_mode.lineage_is_settled()


def _slots_restored(state: Any) -> bool:
    """Whether the dashboard's start-up restore has rebuilt the slot set and finished,
    and the lineage the root rule reads is settled (:func:`_lineage_ready`).

    False while the restore is still rebuilding, and false for a gateway that never
    began one (a headless start has no dashboard slots): a reconcile over either set
    would see every root on the target and record the name against slots it never saw,
    and the roots restored afterward would stay on the old conductor for good. False
    too while the session tree is still seeding, so an adopted worker is never read as
    a root.
    """
    began = getattr(state, "_slot_list_rebuild_began", 0.0) or 0.0
    if not (began > 0 and not getattr(state, "slot_list_rebuilding", False)):
        return False
    return _lineage_ready()


async def reconcile(state: Any, *, retry_failed: bool = True) -> dict[str, list[str]] | None:
    """Migrate when the configured conductor differs from the one last applied.

    Deferred (``None``, nothing read or written) until :func:`_slots_restored`; the
    retry loop asks again. Deferred the same way, ahead of every other gate, while the
    config read the settings came from failed (:func:`_config_unread`): at a boot those
    names are then the shipped defaults, under a live tear the last good read's, and on
    a live reload whose files parse but whose ``agent`` section was discarded that
    section's defaults, but in every case not what the file names now. Every pass
    checks the configured extras first (:func:`check_extra_agents`), on either side of
    the restore gate, whatever this one then decides about the configured name.

    ``None`` when there was nothing to do. A first start (nothing recorded) records
    the current name and moves nothing. A configured name that is not a usable
    agent template (a typo, a name that is only a crewmate's) moves nothing: it is logged, named in one
    notice, and every reader keeps the conductor last applied
    (:func:`kiro_crew.crew_mode.set_unusable`).
    """
    from kiro_crew import crew_mode

    global _unreadable_logged

    if _config_unread():
        # Ahead of every other gate, including the name checks. At a boot, where there
        # is no previous snapshot to keep, a torn file is adopted as DEFAULTS, so the
        # extras read EMPTY and the conductor reads as the default one: this pass would
        # check no name, DROP the verdicts a read that worked earned
        # (``crew_mode.note_extra_agents`` forgets a name the setting does not list),
        # and see every root as owed a move onto the default conductor. A live reload
        # whose files parse but whose ``agent`` section was discarded is the same case
        # in a running process: no file is torn, so ``config.live._keep_last_valid``
        # adopts that load as it is and the section reads as its defaults. A live tear
        # is milder -- ``_keep_last_valid`` keeps the person's own values beside the
        # torn mark -- and holds off all the same, because what the file names now is
        # unknown and a move cannot be undone.
        # Skipping the name checks has its own narrow cost: a name no verdict covers
        # yet stays unverified while the read fails, so it is no conductor, and a chat
        # created on it in that window is born with no Crew Mode stamp. A name already
        # answered keeps its verdict (nothing here forgets one), though in the two
        # states that read the section as its defaults the setting reads empty, so the
        # name is no conductor until a read works. No root moves while the read fails,
        # the one on an unverified name included; once a read works the exemption reads
        # the SETTING, so that root stays where it is whatever its verdict.
        return None
    # Ahead of the restore gate on purpose. A usable extra is a CONDUCTOR
    # (``crew_mode.conductor_agents``), so a chat created while the restore still runs
    # is stamped from that verdict (``crew_mode.stamp_for_switch``); a name check
    # behind the gate would leave every chat born in that window unstamped, a root
    # only while the setting still names its agent. The gate itself is there for the
    # other half: so a pass never records the applied conductor against a half-built
    # slot set. The migration's exemption needs none of this -- it reads the SETTING
    # (:func:`_exempt`), in every state a verdict can be in.
    await check_extra_agents()
    if not _slots_restored(state):
        return None
    configured = crew_mode.configured_crew_mode_agent()
    try:
        applied = await asyncio.to_thread(read_applied)
    except AppliedUnreadable as exc:
        # Nothing is recorded and nothing moves: the retry loop and the next start
        # read the file again, and a readable file lets the pass run.
        if not _unreadable_logged:
            _unreadable_logged = True
            logger.warning(
                "crew mode: %s is unreadable; Crew Mode chats stay where they are "
                "until it can be read (%s)",
                STATE_FILENAME,
                exc,
            )
        return None
    _unreadable_logged = False
    if configured != applied:
        answer = await asyncio.to_thread(_usable, configured)
        # A check that got no answer is not this name's refusal: :data:`UNDECIDED`
        # says what the configured conductor's rule makes of each such answer.
        why = UNDECIDED.get(answer, answer)
        if why:
            fallback = applied or crew_mode.DEFAULT_CREW_MODE_AGENT
            first = crew_mode.crew_mode_agent() == configured
            crew_mode.set_unusable(configured, fallback)
            if first:
                logger.error(
                    "agent.crew_mode_agent names %r, which cannot run Crew Mode (%s); "
                    "Crew Mode chats stay on %r",
                    configured,
                    why,
                    fallback,
                )
                _audit("*", fallback, configured, "denied", why)
                _notify(
                    state,
                    "Crew Mode conductor not changed",
                    f"agent.crew_mode_agent names {configured}, which is not an agent "
                    f"template ({why}). Crew Mode chats stay on {fallback} until it is "
                    "installed or the setting changes.",
                )
            return None
    crew_mode.clear_unusable()
    target = crew_mode.crew_mode_agent()
    if applied is None:
        await asyncio.to_thread(write_applied, target)
        return None
    if applied == target and not _pending:
        return None
    return await migrate(state, target, retry_failed=retry_failed)


def history_slot_key(key: str) -> str:
    """A saved session's stem (``dashboard_chat-3-1792...``) as its slot key (``chat-3-1792...``).

    A resume round-trip can stack the prefix (``dashboard_dashboard_<slot>``), so
    every layer comes off.
    """
    out = key
    while True:
        for prefix in ("dashboard_", "dashboard:"):
            if out.startswith(prefix):
                out = out[len(prefix) :]
                break
        else:
            return out


def _closed_roots(log: Any) -> list[str]:
    """Slot keys of saved sessions whose metadata says they are Crew Mode roots. BLOCKING."""
    from kiro_crew import crew_mode

    conductors = crew_mode.conductor_agents()
    # The persisted lineage outranks the birth stamp: an adopted conductor's saved
    # line still says "no creator", but the session tree holds its parent edge.
    parents = crew_mode.persisted_parents()
    # A conductor another chat made and then let go keeps that birth stamp on its
    # line; the session tree's release record is what makes it a root.
    released = crew_mode.released_slots()
    found: list[str] = []
    for row in log.list_sessions():
        key = str(row.get("key") or "")
        if not key or (row.get("agent") not in conductors and not row.get(crew_mode.STAMP_FIELD)):
            continue
        if history_slot_key(key) in parents:
            continue
        try:
            meta = log.get_metadata(key)
        except Exception:
            # A row whose metadata cannot be read is left out; one bad row must not stop the rest.
            continue
        if isinstance(meta, dict) and crew_mode.saved_row_is_root(
            meta, released=history_slot_key(key) in released
        ):
            found.append(history_slot_key(key))
    return found


async def learn_closed_roots(state: Any) -> bool:
    """Load the closed Crew Mode roots from saved metadata. True when a live slot moved.

    Run by :func:`on_start`, off the boot path, so the slot frame that follows hides
    the workers of a root whose tab was closed before this process ran. True when a
    root this call learned is the creator of a live slot: that slot's row is now a
    worker, so the caller owes a slot frame.
    """
    from kiro_crew import crew_mode

    log = getattr(state, "conversation_log", None)
    if log is None:
        return False
    try:
        found = await asyncio.to_thread(_closed_roots, log)
    except Exception:
        logger.debug("crew mode: closed roots not loaded", exc_info=True)
        return False
    new = set(found) - crew_mode.known_roots()
    crew_mode.note_roots(found)
    if not new:
        return False
    return any(
        str(getattr(slot, field, "") or "") in new
        for slot in list(getattr(state, "_slots", {}).values())
        for field in ("_created_by", "_saved_created_by")
    )


async def on_start(state: Any) -> None:
    """The start pass: learn closed roots, then reconcile.

    It writes no stamp: a conductor root from before Crew Mode had a switch is Crew
    Mode by its template alone (:func:`crew_mode.slot_is_crew_mode_root`), and the
    stamp means the chat TURNED Crew Mode on, which gates the folder rule.
    Backfilling it would take an old chat's folders away on a restart.
    """
    moved = await learn_closed_roots(state)
    if moved:
        try:
            state.push_slots_update()
        except Exception:
            logger.debug("crew mode: push_slots_update failed", exc_info=True)
    await reconcile(state)


#: How long :func:`run` waits for the start-up restore to rebuild the slot set before
#: the start pass. The restore arms its own deadline, so the wait ends on its own; the
#: bound is the backstop for a state that never began a rebuild.
RESTORE_WAIT_SECS = 120.0

#: How often :func:`_await_restore` re-reads the restore's state.
RESTORE_POLL_SECS = 0.5


async def _await_restore(state: Any, *, limit: float = RESTORE_WAIT_SECS) -> None:
    """Wait until the start-up restore has rebuilt the slot set, bounded.

    The restore runs behind a cautious-boot pause and rebuilds the slots one by one;
    a reconcile that ran over the half-built set would see every root on the target
    and record the name, and the roots restored after it would stay on the old
    conductor (``applied == target`` returns early from then on).
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while (
        getattr(state, "slot_list_rebuilding", False) or not _lineage_ready()
    ) and loop.time() < deadline:
        await asyncio.sleep(RESTORE_POLL_SECS)
    # A restore (or a seed) still running past the bound is not treated as done:
    # ``reconcile`` defers on :func:`_slots_restored` itself, and the retry loop asks
    # again.


async def run(state: Any, *, start_delay: float = 2.0) -> None:
    """The dashboard's background task, started once its restore has rebuilt the slot
    set: the start pass, then retry busy roots. A headless gateway never starts it.

    It first reads the conductor mode pause file off-loop, so the sidebar and the sends
    that consult it find it in memory.
    """
    from kiro_crew import crew_pause

    try:
        await asyncio.to_thread(crew_pause.load)
    except Exception:
        logger.warning("crew pause preload failed", exc_info=True)
    await asyncio.sleep(start_delay)
    await _await_restore(state)
    try:
        await on_start(state)
    except Exception:
        logger.warning("crew mode start pass failed", exc_info=True)
    while True:
        await asyncio.sleep(RETRY_SECS)
        try:
            # Roots still owed a move, and a recorded name that is not yet the
            # target (a migration cancelled before it visited every root).
            await reconcile(state, retry_failed=False)
        except Exception:
            logger.warning("crew mode migration retry failed", exc_info=True)


async def on_config_change(state: Any, cfg: Any = None) -> None:
    """``agent.crew_mode_agent`` changed: move every root onto the new conductor.

    *cfg* is the new config the watcher loaded; it is remembered first so every
    reader (the lock, the slot list) agrees on the new name before a root moves.
    """
    from kiro_crew import crew_mode

    if cfg is not None:
        crew_mode.remember(cfg)
    # A change applied while the start-up restore is still rebuilding the slots would
    # reconcile the half-built set and record the name against it; the roots restored
    # afterward would then never move. Same barrier as the start pass.
    await _await_restore(state)
    try:
        await reconcile(state)
    except Exception:
        logger.warning("crew mode migration after a config change failed", exc_info=True)


def schedule_on_config_change(state: Any, cfg: Any = None) -> asyncio.Task[None]:
    """Start :func:`on_config_change` as a tracked background task and return it.

    The config watcher runs each applier under a 10 s bound and cancels it on
    timeout; a migration resets sessions and can take longer, so it runs off the
    applier, never under that bound. *cfg* is remembered first, synchronously.
    """
    from kiro_crew import crew_mode

    if cfg is not None:
        crew_mode.remember(cfg)
    task = asyncio.create_task(on_config_change(state), name="crew-mode-migration")
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    return task
