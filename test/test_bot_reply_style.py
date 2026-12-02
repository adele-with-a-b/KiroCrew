"""A Bot's own reply style reaches its chats and its workers' chats, and nothing else.

``agents.<name>.verbosity`` (``""`` = Inherited) replaces ``dashboard.verbosity`` in
the ``[RESPONSE PREFERENCES]`` frame of the sessions the Bot's Permissions reach:
its own chat and the chats of its own workers, matched off the session's attested
execution record (``context_assembly.reply_style``). What these tests hold:

* a Bot on Inherited, every session that is not a Bot's, and a call with no record
  get a frame byte-equal to the Crew's;
* a Bot with a pick gets its level at session start, in its workers' chats, in a
  scheduled run on its worker, on another transport, in the re-send after a
  compaction and in a side turn, and the Conductor's record of what its context
  holds equals the frame sent;
* a deleted Bot, an id that resolves to no Bot and junk on the record read as the
  Crew's level, never as "no rules"; a sub-agent still gets no frame.

The Crew sits on ``answer_only`` and Bot Briar picks ``concise`` unless a test says
otherwise, so a frame that ignored the pick would carry the wrong rules.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import held_blocks
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.context import (
    _MULTIBYTE_TABLE,
    _RESPONSE_PREFERENCES_HEADER,
    ContextBuilder,
    _build_response_preferences_section,
)
from kiro_crew.context_assembly.reply_style import reply_level_for
from kiro_crew.dashboard import side_context
from kiro_crew.dashboard.side_prompts import build_side_format_prompt
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.learn import LessonStore
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

CONCISE = "## Reply style: Concise"
ANSWER_ONLY = "## Reply style: Answer Only"
STYLE = "## Reply style:"
REINJECTED = "[REINJECTED AFTER COMPACTION — response preferences]"


def _folded(text: str) -> str:
    """``build_message`` folds multibyte punctuation; compare through the same fold."""
    return text.translate(_MULTIBYTE_TABLE)


def _bot_chat(member_id: str = "briar", name: str = "Briar") -> ExecutionContext:
    """A Bot's own chat: a ``member`` record on the conductor."""
    store = MemoryStoreRef(f"{member_id}-store", member_id=member_id)
    return ExecutionContext(member_id, store, "member", MATE_CONDUCTOR_AGENT, selection_name=name)


def _bot_worker(member_id: str = "briar") -> ExecutionContext:
    """A worker the Bot opened: a ``template`` record on the worker with the Bot's id."""
    store = MemoryStoreRef(f"{member_id}-store", member_id=member_id)
    return ExecutionContext(
        member_id, store, "template", MATE_WORKER_AGENT, selection_name=MATE_WORKER_AGENT
    )


def _template_chat(template: str = "kirocrew") -> ExecutionContext:
    """A session no Bot owns: a ``template`` record on the shared store."""
    return ExecutionContext(None, MemoryStoreRef("default"), "template", template)


def _cfg(crew: str = "answer_only", language: str = "", **bots: tuple[str, str]):
    """The loaded config with the Crew's level, a language and *bots* (name -> (id, level))."""
    cfg = KiroCrewConfig.load()
    cfg.dashboard.verbosity = crew
    cfg.dashboard.preferred_language = language
    for name, (member_id, level) in bots.items():
        cfg.agents[name] = KiroCrewAgentConfig(
            kiro_agent="kirocrew", member_id=member_id, verbosity=level
        )
    return cfg


def _seed(crew: str = "answer_only", language: str = "", **bots: tuple[str, str]) -> None:
    """Write :func:`_cfg` to the test-isolated home, where ``build_message`` loads it."""
    _cfg(crew, language, **bots).save()


def _builder(tmp_path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )


def _start(tmp_path, execution, *, session_key: str = "dashboard:briar", **kwargs) -> str:
    msg, _ = _builder(tmp_path).build_message(
        "first turn",
        is_new_session=True,
        session_key=session_key,
        execution_context=execution,
        **kwargs,
    )
    return msg


class TestTheLevel:
    """``reply_level_for`` and the frame it feeds, with the real Bot matcher."""

    def test_a_bot_chat_and_its_worker_read_the_bots_pick(self):
        cfg = _cfg(Briar=("briar", "concise"))
        assert reply_level_for(cfg, _bot_chat()) == "concise"
        assert reply_level_for(cfg, _bot_worker()) == "concise"

    @pytest.mark.parametrize("language", ["", "fr"])
    @pytest.mark.parametrize("crew", ["default", "concise", "answer_only"])
    def test_inherited_and_every_other_session_get_the_crews_frame_byte_for_byte(
        self, crew, language
    ):
        cfg = _cfg(crew, language, Briar=("briar", "concise"), Ash=("ash", ""))
        crews = _build_response_preferences_section(cfg)
        for record in (
            None,
            _bot_chat("ash", "Ash"),  # a Bot on Inherited
            _bot_worker("ash"),  # that Bot's worker
            _template_chat(),  # a plain chat
            _template_chat(MATE_WORKER_AGENT),  # a worker no Bot opened
            _template_chat("kirocrew-worker"),
        ):
            assert _build_response_preferences_section(cfg, record) == crews, record

    def test_a_pick_of_default_drops_the_style_rules_and_keeps_the_language(self):
        cfg = _cfg("answer_only", "fr", Briar=("briar", "default"))
        frame = _build_response_preferences_section(cfg, _bot_chat())
        assert STYLE not in frame
        assert "## Reply language" in frame
        silent = _cfg("answer_only", "", Briar=("briar", "default"))
        assert _build_response_preferences_section(silent, _bot_chat()) == ""

    def test_the_language_stays_the_crews(self):
        cfg = _cfg("answer_only", "fr", Briar=("briar", "concise"))
        frame = _build_response_preferences_section(cfg, _bot_chat())
        assert CONCISE in frame
        assert "reply in French" in frame

    @pytest.mark.parametrize(
        "record",
        [
            _bot_chat("gone", "Gone"),  # a Bot deleted from the config
            _bot_worker("gone"),
        ],
        ids=["deleted-bot-chat", "deleted-bot-worker"],
    )
    def test_a_record_that_names_no_bot_reads_the_crews_level(self, record):
        cfg = _cfg(Briar=("briar", "concise"))
        assert reply_level_for(cfg, record) == "answer_only"
        assert ANSWER_ONLY in _build_response_preferences_section(cfg, record)

    def test_an_id_two_bots_share_reads_the_crews_level(self):
        cfg = _cfg(Briar=("briar", "concise"), Twin=("briar", "default"))
        assert reply_level_for(cfg, _bot_worker()) == "answer_only"

    @pytest.mark.parametrize("junk", ["loud", 3, None, ["concise"], "Concise"])
    def test_junk_on_the_record_reads_the_crews_level_never_no_rules(self, junk):
        cfg = _cfg(Briar=("briar", ""))
        object.__setattr__(cfg.agents["Briar"], "verbosity", junk)
        assert reply_level_for(cfg, _bot_chat()) == "answer_only"
        assert ANSWER_ONLY in _build_response_preferences_section(cfg, _bot_chat())

    def test_a_matcher_that_raises_reads_the_crews_level(self, monkeypatch):
        def _boom(config, execution):
            raise RuntimeError("unreadable")

        monkeypatch.setattr("kiro_crew.dashboard.crewmate_approval.crewmate_name_for", _boom)
        cfg = _cfg(Briar=("briar", "concise"))
        assert reply_level_for(cfg, _bot_chat()) == "answer_only"

    def test_a_config_stub_without_agents_reads_its_dashboard_level(self):
        stub = SimpleNamespace(dashboard=SimpleNamespace(verbosity="concise"))
        assert reply_level_for(stub, _bot_chat()) == "concise"
        assert reply_level_for(stub) == "concise"


@pytest.fixture
def bot_record(monkeypatch):
    """Make records the Bot matcher names after a Bot, for the ``build_message`` tests.

    These tests hold what ``build_message`` hands the builder at each site. A real
    Bot record also builds the Bot's own envelope, which needs the Bot's installed
    agent files, so here a plain record is named after the Bot by the matcher
    alone; :class:`TestTheLevel` holds the matcher on real Bot records.
    """
    from kiro_crew.dashboard import crewmate_approval

    names: dict[ExecutionContext, str] = {}
    real = crewmate_approval.crewmate_name_for

    def _name_for(config, execution):
        return names.get(execution) or real(config, execution)

    monkeypatch.setattr(crewmate_approval, "crewmate_name_for", _name_for)

    def _make(bot: str = "Briar", template: str = "") -> ExecutionContext:
        record = _template_chat(template or f"{bot.lower()}-session")
        names[record] = bot
        return record

    return _make


class TestSessionStart:
    """The frame ``build_message`` mints at session start, on every path."""

    def test_the_bots_chat_carries_its_pick(self, tmp_path, bot_record):
        _seed(Briar=("briar", "concise"))
        msg = _start(tmp_path, bot_record())
        assert CONCISE in msg
        assert ANSWER_ONLY not in msg

    def test_the_bots_worker_carries_its_pick(self, tmp_path, bot_record):
        _seed(Briar=("briar", "concise"))
        worker = bot_record(template=MATE_WORKER_AGENT)
        msg = _start(tmp_path, worker, session_key="dashboard:briar-worker")
        assert CONCISE in msg
        assert ANSWER_ONLY not in msg

    def test_a_scheduled_run_on_the_bots_worker_carries_its_pick(self, tmp_path, bot_record):
        """A Bot's cron turn runs on its worker, with a minimal session start."""
        _seed(Briar=("briar", "concise"))
        worker = bot_record(template=MATE_WORKER_AGENT)
        msg = _start(tmp_path, worker, session_key="cron:briar-digest", minimal_context=True)
        assert CONCISE in msg
        assert ANSWER_ONLY not in msg

    @pytest.mark.parametrize(
        ("session_key", "runtime_source"),
        [("slack:C1:1.2", "slack"), ("telegram:42", "telegram")],
    )
    def test_the_bots_chat_on_another_transport_carries_its_pick(
        self, tmp_path, bot_record, session_key, runtime_source
    ):
        """The level follows the record, not the interface carrying the turn."""
        _seed(Briar=("briar", "concise"))
        msg = _start(tmp_path, bot_record(), session_key=session_key, runtime_source=runtime_source)
        assert CONCISE in msg
        assert ANSWER_ONLY not in msg

    def test_the_record_is_read_off_the_session_when_none_is_passed(
        self, tmp_path, bot_record, monkeypatch
    ):
        """A transport that passes no record gets the one the session key carries."""
        _seed(Briar=("briar", "concise"))
        record = bot_record()
        monkeypatch.setattr(
            "kiro_crew.execution_context.read_session_execution",
            lambda key, **_kw: record if key == "slack:C1:9.9" else None,
        )
        msg = _start(tmp_path, None, session_key="slack:C1:9.9", runtime_source="slack")
        assert CONCISE in msg

    @pytest.mark.parametrize("kind", ["no-record", "bot-on-inherited", "plain", "worker"])
    def test_no_other_chat_takes_the_pick(self, tmp_path, bot_record, kind):
        _seed(Briar=("briar", "concise"), Ash=("ash", ""))
        bot_record()  # Briar's record exists; the chat built here is not it
        record = {
            "no-record": None,
            "bot-on-inherited": bot_record("Ash"),
            "plain": _template_chat(),
            "worker": _template_chat(MATE_WORKER_AGENT),
        }[kind]
        msg = _start(tmp_path, record, session_key="dashboard:other")
        assert ANSWER_ONLY in msg
        assert CONCISE not in msg
        crews = _build_response_preferences_section(KiroCrewConfig.load())
        assert _folded(crews) in msg

    def test_a_sub_agent_of_the_bot_still_gets_no_frame(self, tmp_path, bot_record):
        _seed(Briar=("briar", "concise"))
        msg = _start(tmp_path, bot_record(), session_key="subagent:abc123")
        assert _folded(_RESPONSE_PREFERENCES_HEADER) not in msg

    def test_a_pick_of_default_sends_no_frame_without_a_language(self, tmp_path, bot_record):
        _seed(Briar=("briar", "default"))
        msg = _start(tmp_path, bot_record())
        assert _folded(_RESPONSE_PREFERENCES_HEADER) not in msg
        assert STYLE not in msg


class TestAfterACompaction:
    def test_the_resend_carries_the_bots_pick(self, tmp_path, bot_record):
        _seed(Briar=("briar", "concise"))
        msg, _ = _builder(tmp_path).build_message(
            "carry on",
            is_new_session=False,
            session_key="dashboard:briar",
            needs_reinjection=True,
            execution_context=bot_record(),
        )
        assert _folded(REINJECTED) in msg
        assert CONCISE in msg
        assert ANSWER_ONLY not in msg

    def test_the_resend_of_another_chat_keeps_the_crews_level(self, tmp_path):
        _seed(Briar=("briar", "concise"))
        msg, _ = _builder(tmp_path).build_message(
            "carry on",
            is_new_session=False,
            session_key="dashboard:other",
            needs_reinjection=True,
            execution_context=_template_chat(),
        )
        assert ANSWER_ONLY in msg
        assert CONCISE not in msg


class TestHeldRecord:
    """A Conductor chat's record of what its context holds must equal what was sent."""

    KEY = "dashboard:briar-held"

    @pytest.fixture(autouse=True)
    def _record(self):
        held_blocks.begin_turn(self.KEY, fresh=True)
        yield
        held_blocks.drop(self.KEY)

    def test_the_record_holds_the_frame_the_bots_chat_was_sent(self, tmp_path, bot_record):
        _seed(Briar=("briar", "concise"))
        record = bot_record()
        msg = _start(tmp_path, record, session_key=self.KEY)
        frame = _build_response_preferences_section(KiroCrewConfig.load(), record)
        assert CONCISE in frame
        assert _folded(frame) in msg
        assert held_blocks.holds(self.KEY, held_blocks.RESPONSE_PREFERENCES, frame)

    def test_a_held_frame_is_not_sent_again(self, tmp_path, bot_record):
        _seed(Briar=("briar", "concise"))
        record = bot_record()
        _start(tmp_path, record, session_key=self.KEY)
        again = _start(tmp_path, record, session_key=self.KEY)
        assert _folded(_RESPONSE_PREFERENCES_HEADER) not in again


class TestSideTurn:
    def _slot(self):
        return SimpleNamespace(messages=[], _side=None, key="parent", agent=None)

    def test_a_side_turn_in_the_bots_chat_carries_its_pick(self):
        cfg = _cfg(Briar=("briar", "concise"))
        assert CONCISE in build_side_format_prompt(cfg, _bot_chat())
        out = side_context.build_side_message(
            self._slot(), "why?", is_first_turn=True, cfg=cfg, execution=_bot_chat()
        )
        assert CONCISE in out
        assert ANSWER_ONLY not in out

    def test_a_side_turn_with_no_record_keeps_the_crews_level(self):
        cfg = _cfg(Briar=("briar", "concise"))
        assert build_side_format_prompt(cfg) == build_side_format_prompt(cfg, None)
        assert ANSWER_ONLY in build_side_format_prompt(cfg)

    def test_the_parent_record_is_read_off_the_parents_transcript_key(self, monkeypatch):
        record = _bot_chat()
        seen: list[str] = []

        def _read(session_key, **_kw):
            seen.append(session_key)
            return record

        monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", _read)
        slot = SimpleNamespace(key="briar-slot", linked_session_key="dashboard:briar")
        assert side_context.parent_execution(slot) is record
        assert seen == ["dashboard:briar"]

    def test_an_unreadable_parent_record_is_no_record(self, monkeypatch):
        def _read(session_key, **_kw):
            raise RuntimeError("unreadable")

        monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", _read)
        slot = SimpleNamespace(key="briar-slot", linked_session_key="dashboard:briar")
        assert side_context.parent_execution(slot) is None
