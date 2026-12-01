"""A claude chat's own compaction threshold makes Crew compact it.

claude compacts on its own (``ACP_BACKENDS_HARNESS_MANAGED_COMPACTION``), and Crew
hands it ``/compact`` as a prompt that Claude Code runs as its own command
(``ACP_BACKENDS_HARNESS_COMPACT_PROMPT``). A chat that follows the global
``session.autocompact_pct`` is left to Claude Code. A threshold of the chat's own
(the slider's override, or its agent's ``autocompact_pct``) is Crew's to apply, so
the turn-end gate compacts the chat there, through the claude branch of
``_compact_session`` (``provider.compact()``). A turn Claude Code started on its own
and nobody has read yet holds no turn permit, so the compaction stands down while
one is pending.

Invariant: with a threshold of its own a claude chat is compacted at it; without one
it is declined as before; KAS and kiro-cli answer as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
import types
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import KiroCrewAgentConfig
from kiro_crew.providers import acp_turns
from kiro_crew.session import SessionManager
from kiro_crew.session_compaction import explicit_threshold_compacts
from kiro_crew.testing.wait import finished

KEY = "dashboard:claude-explicit-threshold"
CREW = "orch"


@pytest.fixture
def cfg() -> KiroCrewConfig:
    c = KiroCrewConfig()
    c.session.timeout_secs = 2
    c.session.autocompact_pct = 90.0
    return c


@pytest.fixture(autouse=True)
def _claude_branch(_floor_monkeypatch) -> None:
    """Route the doubles through the claude branch of ``_compact_session``, as a real
    claude ``AcpProvider`` is routed."""
    _floor_monkeypatch.setattr("kiro_crew.session._is_claude_backend", lambda p: True)


class _Claude:
    """Knobs one test turns on its claude-shaped provider."""

    def __init__(self, pct: float) -> None:
        self.pct = pct
        #: Whether a turn Claude Code started on its own waits unread.
        self.agent_turn = False
        #: ``session.semaphore.locked()`` at each pending read, when a session is known.
        self.permit_held_at_read: list[bool] = []
        self.session: Any = None
        #: When set, ``compact()`` raises it.
        self.fail: BaseException | None = None


def _factory(claude: _Claude):
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        m.has_active_turn = lambda: False
        m.context_usage_pct = lambda: claude.pct
        m.context_usage_unknown = lambda: False
        # claude's capability answers, set explicitly: a bare mock attribute would
        # read as no answer at all.
        m.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
        m.manual_compact_unsupported_backend = None
        m.harness_managed_compaction_backend = ACP_BACKEND_CLAUDE
        m.compaction_unmanaged_backend = None
        m.compaction_self_managed = True
        m.harness_compact_verb_advertised = False

        def _pending() -> bool:
            if claude.session is not None:
                claude.permit_held_at_read.append(claude.session.semaphore.locked())
            return claude.agent_turn

        m.agent_turn_pending = _pending

        async def _compact(*_args, **_kwargs):
            if claude.fail is not None:
                raise claude.fail
            claude.pct = 5.0

        m.compact = AsyncMock(side_effect=_compact)
        return m

    return factory


@contextlib.asynccontextmanager
async def _managed(cfg: KiroCrewConfig, claude: _Claude):
    mgr = SessionManager(cfg, provider_factory=_factory(claude))
    try:
        yield mgr
    finally:
        await mgr.close_all()


async def _live(mgr: SessionManager, claude: _Claude) -> Any:
    provider, _, _ = await mgr.get_or_create(KEY)
    mgr.release(KEY)
    claude.session = mgr._sessions[KEY]
    return provider


async def _drain_background(mgr: SessionManager) -> None:
    pending = [t for t in mgr._background_tasks if not t.done()]
    if pending:
        await finished(
            asyncio.gather(*pending, return_exceptions=True),
            what="the manager's background compaction tasks",
        )


class TestOwnThresholdCompacts:
    @pytest.mark.asyncio
    async def test_override_compacts_above_it(self, cfg) -> None:
        claude = _Claude(21.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            mgr.set_autocompact_pct(KEY, 20.0)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)

            assert await mgr.compact_if_needed(KEY) == "ok"

            provider.compact.assert_awaited_once()
            callback.assert_awaited_once()
            assert callback.await_args.kwargs["success"] is True

    @pytest.mark.asyncio
    async def test_agent_default_counts_as_its_own_threshold(self, cfg) -> None:
        claude = _Claude(31.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            cfg.agents = {CREW: KiroCrewAgentConfig(kiro_agent="kirocrew", autocompact_pct=30.0)}
            mgr._sessions[KEY].capability_member = CREW

            assert await mgr.compact_if_needed(KEY) == "ok"
            provider.compact.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_turn_end_reading_is_due_and_compacts(self, cfg) -> None:
        """The reading a running turn's notice asks, then the check every turn's end runs."""
        claude = _Claude(21.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            mgr.set_autocompact_pct(KEY, 20.0)

            assert mgr.compaction_due_after_turn(KEY, provider) is True
            mgr.check_context_usage(KEY, provider)
            await _drain_background(mgr)

            provider.compact.assert_awaited_once()
            assert KEY not in mgr._compacting


class TestNoThresholdOfItsOwn:
    @pytest.mark.asyncio
    async def test_global_threshold_leaves_it_to_claude_code(self, cfg, caplog) -> None:
        """Global 90, no override, no agent default: unchanged, Claude Code compacts it."""
        claude = _Claude(91.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            caplog.clear()
            with caplog.at_level(logging.INFO, logger="kiro_crew.session"):
                assert await mgr.compact_if_needed(KEY) == "compact_unsupported"
            provider.compact.assert_not_awaited()
            assert mgr.compaction_due_after_turn(KEY, provider) is False
        loud = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert not loud, [r.getMessage() for r in loud]

    @pytest.mark.asyncio
    async def test_clearing_the_override_restores_the_decline(self, cfg) -> None:
        claude = _Claude(91.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            mgr.set_autocompact_pct(KEY, 20.0)
            mgr.set_autocompact_pct(KEY, None)

            assert await mgr.compact_if_needed(KEY) == "compact_unsupported"
            provider.compact.assert_not_awaited()


class TestFailedCompactKeepsTheChat:
    @pytest.mark.asyncio
    async def test_failure_arms_cooldown_without_recycling(self, cfg) -> None:
        claude = _Claude(21.0)
        claude.fail = RuntimeError("compact refused")
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            session = mgr._sessions[KEY]
            mgr.set_autocompact_pct(KEY, 20.0)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)

            assert await mgr.compact_if_needed(KEY) == "failed"

            assert mgr._sessions.get(KEY) is session, "not recycled"
            provider.shutdown.assert_not_awaited()
            assert mgr._compact_cooldown_until[KEY] > time.monotonic()
            callback.assert_awaited_once()
            assert callback.await_args.kwargs["success"] is False
            assert not session.semaphore.locked()
            # The cooldown holds the next crossing back.
            assert await mgr.compact_if_needed(KEY) == "cooldown"
            provider.compact.assert_awaited_once()


class TestAgentStartedTurnStandsDown:
    @pytest.mark.asyncio
    async def test_pending_agent_turn_defers_and_the_next_end_compacts(self, cfg) -> None:
        """No ``/compact`` goes into a turn Claude Code started on its own: the
        compaction is deferred with no cooldown and no notice, the permit is handed
        back, and the next turn end compacts."""
        claude = _Claude(21.0)
        claude.agent_turn = True
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            session = mgr._sessions[KEY]
            mgr.set_autocompact_pct(KEY, 20.0)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)

            assert await mgr.compact_if_needed(KEY) == "busy"

            provider.compact.assert_not_awaited()
            callback.assert_not_awaited()
            assert KEY not in mgr._compact_cooldown_until
            assert not session.semaphore.locked()
            assert claude.permit_held_at_read == [True], "read with the permit held"

            claude.agent_turn = False
            assert await mgr.compact_if_needed(KEY) == "ok"
            provider.compact.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_turn_seen_where_the_prompt_is_written_stands_down(self, cfg) -> None:
        """The probe reads no turn at the stand-down and a pending one where
        ``compact()`` is about to write the prompt, after its readiness wait: nothing
        is sent and the compaction is deferred as at the stand-down."""
        claude = _Claude(21.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            mgr.set_autocompact_pct(KEY, 20.0)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)
            reads = iter([False, True])
            provider.agent_turn_pending = lambda: next(reads)
            sent: list[str] = []

            async def _stream_events(message: str):
                sent.append(message)
                return
                yield

            # The provider's own compact(), over a client that records what it sends.
            provider._client = SimpleNamespace(stream_events=_stream_events)
            provider.essential_delivery = SimpleNamespace(invalidate=lambda: None)
            provider.compact = types.MethodType(acp_turns.compact, provider)

            assert await mgr.compact_if_needed(KEY) == "busy"

            assert sent == [], "no /compact written into the agent's turn"
            assert next(reads, "both read") == "both read"
            callback.assert_not_awaited()
            assert KEY not in mgr._compact_cooldown_until

            reads = iter([False, False])
            assert await mgr.compact_if_needed(KEY) == "ok"
            assert sent == ["/compact"]


class TestTheTurnEndRetries:
    @pytest.mark.asyncio
    async def test_a_deferred_compaction_is_retried_at_the_next_turn_end(
        self, cfg, monkeypatch
    ) -> None:
        """The road a person meets: the check each turn's end runs defers while a turn
        Claude Code started waits unread, and the next turn's end compacts."""
        claude = _Claude(21.0)
        claude.agent_turn = True
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            mgr.set_autocompact_pct(KEY, 20.0)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)
            outcomes: list[str] = []
            compact_session = mgr._compact_session

            async def _recorded(key: str, pct: float) -> str:
                outcomes.append(await compact_session(key, pct))
                return outcomes[-1]

            monkeypatch.setattr(mgr, "_compact_session", _recorded)

            mgr.check_context_usage(KEY, provider)
            await _drain_background(mgr)
            assert outcomes == ["busy"]
            provider.compact.assert_not_awaited()
            callback.assert_not_awaited()
            assert KEY not in mgr._compact_cooldown_until

            claude.agent_turn = False
            mgr.check_context_usage(KEY, provider)
            await _drain_background(mgr)
            assert outcomes == ["busy", "ok"]
            provider.compact.assert_awaited_once()
            assert callback.await_args.kwargs["success"] is True


class TestPermitHeldPastTheBudget:
    @staticmethod
    def _tight_budget(mgr: SessionManager) -> None:
        # The budget is the input these tests drive to expiry, so it stays tight.
        # Nothing races it: the permit or the compact stays held until the verdict.
        mgr._compaction._deps = dataclasses.replace(
            mgr._compaction._deps, compact_wait_timeout_secs=lambda: 0.05
        )

    @pytest.mark.asyncio
    async def test_nothing_sent_before_the_budget_is_a_deferral(self, cfg) -> None:
        """A turn holds the permit past the budget and no ``/compact`` went out: the
        compaction is deferred, with no cooldown and no failure notice."""
        claude = _Claude(21.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            session = mgr._sessions[KEY]
            mgr.set_autocompact_pct(KEY, 20.0)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)
            self._tight_budget(mgr)
            await finished(session.semaphore.acquire(), "the agent's turn taking the permit")
            try:
                outcome = await finished(
                    mgr.compact_if_needed(KEY), "the compaction giving up on that turn"
                )
            finally:
                session.semaphore.release()

            assert outcome == "busy"
            provider.compact.assert_not_awaited()
            callback.assert_not_awaited()
            assert KEY not in mgr._compact_cooldown_until
            assert mgr._sessions.get(KEY) is session, "not recycled"

    @pytest.mark.asyncio
    async def test_a_timeout_after_the_send_still_reads_failed(self, cfg) -> None:
        """Once ``/compact`` is on its way, running out the budget is a failure as
        before: cooldown, failure notice, re-injection armed, session kept."""
        claude = _Claude(21.0)
        async with _managed(cfg, claude) as mgr:
            provider = await _live(mgr, claude)
            session = mgr._sessions[KEY]
            mgr.set_autocompact_pct(KEY, 20.0)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)
            self._tight_budget(mgr)
            never = asyncio.Event()

            async def _stuck(*_args, **_kwargs) -> None:
                # Ended by the compaction's own budget, which cancels it.
                await never.wait()

            provider.compact = AsyncMock(side_effect=_stuck)

            outcome = await finished(mgr.compact_if_needed(KEY), "the compaction timing out")

            assert outcome == "failed"
            provider.compact.assert_awaited_once()
            callback.assert_awaited_once()
            assert callback.await_args.kwargs["success"] is False
            assert mgr._compact_cooldown_until[KEY] > time.monotonic()
            assert session.needs_context_reinjection is True
            assert mgr._sessions.get(KEY) is session, "not recycled"
            assert not session.semaphore.locked()


class TestIdleTriggerLeavesItAlone:
    @pytest.mark.asyncio
    async def test_own_threshold_is_declined_while_idle_as_without_one(self, cfg) -> None:
        """The idle trigger never compacts a claude chat: a turn Claude Code started
        on its own may go unread then. With a threshold of its own the chat is
        declined on the same rung as without one, and nothing is sent."""
        cfg.session.idle_compaction = True
        claude = _Claude(60.0)
        async with _managed(cfg, claude) as mgr:
            mgr.set_idle_compaction_probe(lambda _key: None)
            provider = await _live(mgr, claude)
            callback = AsyncMock()
            mgr.set_compact_callback(callback)

            assert await mgr.compact_if_idle(KEY) == "compact_unsupported"
            mgr.set_autocompact_pct(KEY, 20.0)
            assert await mgr.compact_if_idle(KEY) == "compact_unsupported"

            provider.compact.assert_not_awaited()
            callback.assert_not_awaited()
            assert KEY not in mgr._compact_cooldown_until
            # The turn-end road still compacts it at that threshold.
            assert await mgr.compact_if_needed(KEY) == "ok"
            provider.compact.assert_awaited_once()


class TestOtherHarnessesAnswerAsBefore:
    @staticmethod
    def _provider(backend: str | None, *, verb: bool) -> Any:
        return SimpleNamespace(
            harness_managed_compaction_backend=backend,
            manual_compact_unsupported_backend=None,
            harness_compact_verb_advertised=verb,
        )

    @pytest.mark.parametrize(
        ("backend", "verb", "expected"),
        [
            (ACP_BACKEND_KAS, True, True),
            (ACP_BACKEND_KAS, False, False),
            (None, True, False),
            (None, False, False),
            (ACP_BACKEND_CLAUDE, False, True),
        ],
    )
    def test_explicit_threshold_compacts(self, backend, verb, expected) -> None:
        """KAS still needs its verb, the default harness is not harness-managed (Crew
        compacts it at any threshold elsewhere), and claude needs no verb."""
        assert explicit_threshold_compacts(self._provider(backend, verb=verb)) is expected

    def test_a_real_kiro_provider_is_not_harness_managed(self) -> None:
        from kiro_crew.providers.acp import AcpProvider

        assert explicit_threshold_compacts(AcpProvider(acp_backend=ACP_BACKEND_KIRO)) is False

    def test_a_real_claude_provider_compacts_at_its_own_threshold(self) -> None:
        from kiro_crew.providers.acp import AcpProvider

        provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE)
        assert provider.harness_compact_verb_advertised is False
        assert explicit_threshold_compacts(provider) is True
