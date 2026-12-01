"""The notice on a new conversation whose first usage reading already fills its window
past the chat's compaction threshold (``chat_turn.base_load_notice``)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from turn_harness import Do, Raise, ScriptedProvider, TurnScript, run_turn

from kiro_crew import steering_off
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.config.sections_defaults import DEFAULT_AUTOCOMPACT_PCT
from kiro_crew.dashboard import chat_runner

#: The two first readings the notice was built for: a worker opened in a folder whose
#: instruction file is 481,155 bytes, and the same worker opened outside it.
_LOADED, _UNLOADED, _WINDOW, _FILE_BYTES = 266_664, 80_103, 300_000, 481_155
_KIRO, _CLAUDE, _CODEX = "acp", "claude_code", "codex"

_LOADED_NOTICE = (
    "ℹ This chat started with 266,664 of its 300,000 tokens already used, before any "
    "work. This folder's instruction file AGENTS.md (481,155 bytes) is loaded on every "
    "turn. If this chat runs short of room, open it outside this folder, or shorten "
    "that file."
)


class _Provider(ScriptedProvider):
    """A provider double whose reading, folder, conversation and harness label are set."""

    project = ""
    label = _KIRO
    conversation = "conversation-1"
    reading = (0, 0)
    #: Whether this session's own envelope loaded the project's memory files.
    memory = False

    @property
    def loads_project_memory(self) -> bool:
        return self.memory

    @property
    def cwd(self) -> str:
        return self.project

    @property
    def session_id(self) -> str:
        return self.conversation

    @property
    def context_provider_type(self) -> str:
        return self.label

    def context_window_tokens(self) -> int:
        return self.reading[1]

    def context_used_tokens(self) -> int:
        return self.reading[0]


def _provider(project: Path, used: int, window: int = _WINDOW, **given: Any) -> _Provider:
    provider = _Provider([], None, [])  # type: ignore[arg-type]
    provider.project, provider.reading = str(project), (used, window)
    for name, value in given.items():
        setattr(provider, name, value)
    return provider


def _turn(
    client: _Provider,
    *,
    is_new: bool = True,
    resumed: bool = False,
    slot: SimpleNamespace | None = None,
    agent: str = "",
    blocks: dict[str, int] | None = None,
    threshold: float = DEFAULT_AUTOCOMPACT_PCT,
    replying: bool = False,
) -> SimpleNamespace:
    sessions = SimpleNamespace(effective_autocompact_pct=lambda key: threshold)
    return SimpleNamespace(
        is_new=is_new,
        resumed=resumed,
        client=client,
        slot=slot
        or SimpleNamespace(key="slot-1", agent=agent, messages=[], _session_notice_marks=[]),
        state=SimpleNamespace(sessions=sessions),
        session_key="slot-1",
        kiro_agent=None,
        slot_ctx_blocks=blocks or {},
        has_assistant_text=replying,
        _base_load_judged=False,
        _held_harness_notices=[],
        _held_harness_notices_dropped=0,
    )


@pytest.fixture(autouse=True)
def _own_kiro_home(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # kiro-cli's user-level settings, which decide inheritance, come from KIRO_HOME.
    _floor_monkeypatch.setenv("KIRO_HOME", str(tmp_path))


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    shown: list[str] = []
    monkeypatch.setattr(
        chat_runner, "append_and_surface", lambda *args, **kw: shown.append(args[3])
    )
    return shown


@pytest.fixture
def loaded_folder(tmp_path: Path) -> Path:
    (tmp_path / "AGENTS.md").write_bytes(b"x" * _FILE_BYTES)
    return tmp_path


@pytest.mark.asyncio
async def test_a_chat_that_starts_nearly_full_says_so(rows, loaded_folder):
    await chat_runner._notice_base_load(_turn(_provider(loaded_folder, _LOADED)))

    assert rows == [_LOADED_NOTICE]


@pytest.mark.asyncio
async def test_a_chat_that_starts_with_room_says_nothing_however_full_its_turn_ends(
    rows, loaded_folder
):
    client = _provider(loaded_folder, _UNLOADED)
    turn = _turn(client)
    await chat_runner._notice_base_load(turn)
    # The worker's one long turn ends far past the threshold: its own work, not its folder.
    client.reading = (280_000, _WINDOW)
    await chat_runner._notice_base_load(turn)

    assert rows == []


@pytest.mark.asyncio
async def test_the_rule_is_the_chats_own_compaction_threshold(rows, loaded_folder):
    # 266,664 of 300,000 is 88.9%: under a threshold of 90 compacting still makes room.
    await chat_runner._notice_base_load(_turn(_provider(loaded_folder, _LOADED), threshold=90.0))
    await chat_runner._notice_base_load(
        _turn(_provider(loaded_folder, _UNLOADED, conversation="c2"), threshold=25.0)
    )

    assert len(rows) == 1 and rows[0].startswith("ℹ This chat started with 80,103 of its 300,000")


@pytest.mark.asyncio
@pytest.mark.parametrize("used, window", [(_LOADED, 0), (0, _WINDOW)])
async def test_no_reading_yet_waits_for_the_first_one(rows, loaded_folder, used, window):
    client = _provider(loaded_folder, used, window)
    turn = _turn(client)
    await chat_runner._notice_base_load(turn)
    assert rows == [] and not turn._base_load_judged

    client.reading = (_LOADED, _WINDOW)
    await chat_runner._notice_base_load(turn)
    assert rows == [_LOADED_NOTICE]


@pytest.mark.asyncio
@pytest.mark.parametrize("is_new, resumed", [(False, False), (True, True)])
async def test_only_a_new_conversation_is_judged(rows, loaded_folder, is_new, resumed):
    await chat_runner._notice_base_load(
        _turn(_provider(loaded_folder, _LOADED), is_new=is_new, resumed=resumed)
    )

    assert rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["conversation_replay", "thread_history", "history_prefix"])
async def test_a_first_prompt_that_replays_earlier_turns_is_not_judged(rows, loaded_folder, label):
    turn = _turn(_provider(loaded_folder, _LOADED), blocks={"user": 12, label: 40_000})
    await chat_runner._notice_base_load(turn)

    assert rows == [] and turn._base_load_judged


@pytest.mark.asyncio
async def test_a_folder_with_no_instruction_file_shows_nothing(rows, tmp_path):
    (tmp_path / "README.md").write_bytes(b"x" * _FILE_BYTES)

    await chat_runner._notice_base_load(_turn(_provider(tmp_path, _LOADED)))

    assert rows == []


@pytest.mark.asyncio
async def test_each_conversation_shows_it_once(rows, loaded_folder):
    slot = SimpleNamespace(key="slot-1", agent="", messages=[], _session_notice_marks=[])
    for conversation in ("first", "first", "second"):
        await chat_runner._notice_base_load(
            _turn(_provider(loaded_folder, _LOADED, conversation=conversation), slot=slot)
        )

    assert rows == [_LOADED_NOTICE, _LOADED_NOTICE]


@pytest.mark.asyncio
async def test_a_row_inside_a_reply_segment_lands_when_the_segment_ends(rows, loaded_folder):
    turn = _turn(_provider(loaded_folder, _LOADED), replying=True)
    await chat_runner._notice_base_load(turn)
    assert rows == [] and turn._held_harness_notices == [(_LOADED_NOTICE, None)]

    chat_runner._release_harness_notices(turn)
    assert rows == [_LOADED_NOTICE]


# ── only the files the chat's own harness loads ───────────────────────────────


@pytest.mark.asyncio
async def test_a_kiro_chat_is_not_told_about_a_claude_memory_file(rows, tmp_path):
    (tmp_path / "CLAUDE.md").write_bytes(b"x" * _FILE_BYTES)

    await chat_runner._notice_base_load(_turn(_provider(tmp_path, _LOADED, label=_KIRO)))

    assert rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["kas", _CODEX])
async def test_the_other_agents_md_readers_name_it(rows, loaded_folder, label):
    await chat_runner._notice_base_load(_turn(_provider(loaded_folder, _LOADED, label=label)))

    assert rows == [_LOADED_NOTICE]


@pytest.mark.asyncio
async def test_a_harness_named_nowhere_gets_no_row(rows, loaded_folder):
    await chat_runner._notice_base_load(_turn(_provider(loaded_folder, _LOADED, label="goose")))

    assert rows == []


@pytest.mark.asyncio
async def test_kiro_cli_names_agents_md_only_while_the_folder_inherits_its_defaults(
    rows, loaded_folder
):
    settings = loaded_folder / ".kiro" / "settings"
    settings.mkdir(parents=True)
    (settings / "cli.json").write_text(
        json.dumps({"chat.disableInheritingDefaultResources": True}), encoding="utf-8"
    )

    await chat_runner._notice_base_load(_turn(_provider(loaded_folder, _LOADED, label=_KIRO)))

    assert rows == []


# The ``[Steering resources]`` block Crew's own steering load (Claude Code) writes.
_STEERING_SENT = {"steering": 481_200, "your_message": 40}


@pytest.mark.asyncio
async def test_claude_gets_agents_md_when_crews_load_sends_it(rows, loaded_folder):
    turn = _turn(
        _provider(loaded_folder, _LOADED, label=_CLAUDE, memory=True), blocks=_STEERING_SENT
    )

    await chat_runner._notice_base_load(turn)

    assert rows == [_LOADED_NOTICE]


@pytest.mark.asyncio
async def test_claude_is_not_told_about_agents_md_its_prompt_did_not_carry(rows, loaded_folder):
    # A custom agent, a member chat, the project group off or no Crew spec: no block.
    turn = _turn(
        _provider(loaded_folder, _LOADED, label=_CLAUDE, memory=True), blocks={"your_message": 40}
    )

    await chat_runner._notice_base_load(turn)

    assert rows == []


@pytest.mark.asyncio
async def test_claude_is_not_told_about_agents_md_the_chat_switched_off(
    rows, loaded_folder, monkeypatch
):
    off = frozenset({str((loaded_folder / "AGENTS.md").resolve())})
    monkeypatch.setattr(steering_off, "steering_off_for", lambda key: off if key else frozenset())
    turn = _turn(
        _provider(loaded_folder, _LOADED, label=_CLAUDE, memory=True), blocks=_STEERING_SENT
    )

    await chat_runner._notice_base_load(turn)

    assert rows == []


@pytest.mark.asyncio
async def test_claude_is_not_told_about_agents_md_the_load_does_not_admit(rows, tmp_path):
    # A link out of the folder: the loader's trust base is the folder itself.
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    (elsewhere / "AGENTS.md").write_bytes(b"x" * _FILE_BYTES)
    (project / "AGENTS.md").symlink_to(elsewhere / "AGENTS.md")
    turn = _turn(_provider(project, _LOADED, label=_CLAUDE, memory=True), blocks=_STEERING_SENT)

    await chat_runner._notice_base_load(turn)

    assert rows == []


@pytest.mark.asyncio
async def test_claude_is_not_told_about_agents_md_the_load_withholds(rows, tmp_path):
    (tmp_path / "AGENTS.md").write_bytes(b"---\ninclusion: manual\n---\n" + b"x" * _FILE_BYTES)
    turn = _turn(_provider(tmp_path, _LOADED, label=_CLAUDE, memory=True), blocks=_STEERING_SENT)

    await chat_runner._notice_base_load(turn)

    assert rows == []


# ── only when the files can hold what sits above the threshold ────────────────

#: At 70% of 300,000, 266,664 sits 56,664 tokens over: 226,656 bytes at 4 per token.
_OVER_BYTES = 226_656


@pytest.mark.asyncio
async def test_a_huge_first_message_does_not_blame_a_small_file(rows, tmp_path):
    (tmp_path / "AGENTS.md").write_bytes(b"x" * 2_048)

    await chat_runner._notice_base_load(_turn(_provider(tmp_path, _LOADED)))

    assert rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("size, shown", [(_OVER_BYTES, True), (_OVER_BYTES - 1, False)])
async def test_a_file_that_holds_what_sits_over_the_threshold_is_named(rows, tmp_path, size, shown):
    (tmp_path / "AGENTS.md").write_bytes(b"x" * size)

    await chat_runner._notice_base_load(_turn(_provider(tmp_path, _LOADED)))

    assert len(rows) == (1 if shown else 0)


@pytest.mark.asyncio
async def test_a_large_file_beside_a_bigger_first_message_claims_nothing_compacting_frees(
    rows, loaded_folder
):
    # About 200,000 of the 266,664 tokens are the paste, which compacting frees. The file
    # still holds what sits over the threshold, so the row shows, and claims nothing.
    turn = _turn(_provider(loaded_folder, _LOADED), blocks={"your_message": 800_000})

    await chat_runner._notice_base_load(turn)

    assert len(rows) == 1
    assert "compact" not in rows[0] and "run out" not in rows[0]


@pytest.mark.asyncio
async def test_a_claude_memory_file_that_only_imports_counts_the_imported_one(rows, tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "rules.md").write_bytes(b"y" * _FILE_BYTES)
    (tmp_path / "CLAUDE.md").write_text("@docs/rules.md\n\n", encoding="utf-8")

    await chat_runner._notice_base_load(
        _turn(_provider(tmp_path, _LOADED, label=_CLAUDE, memory=True))
    )

    assert len(rows) == 1
    assert "instruction file docs/rules.md (481,155 bytes) is loaded" in rows[0]


@pytest.mark.asyncio
async def test_a_session_that_loads_no_project_memory_is_not_told_of_a_memory_file(rows, tmp_path):
    # The harness's name decides nothing: the session's own record of what it loaded does.
    (tmp_path / "CLAUDE.md").write_bytes(b"y" * _FILE_BYTES)

    await chat_runner._notice_base_load(_turn(_provider(tmp_path, _LOADED, label=_CLAUDE)))

    assert rows == []


@pytest.mark.asyncio
async def test_each_file_is_named_once_with_its_size(rows, loaded_folder):
    # CLAUDE.md imports AGENTS.md, already counted; .claude/CLAUDE.md is a file of its own.
    (loaded_folder / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    (loaded_folder / ".claude").mkdir()
    (loaded_folder / ".claude" / "CLAUDE.md").write_bytes(b"z" * 2_048)

    await chat_runner._notice_base_load(
        _turn(_provider(loaded_folder, _LOADED, label=_CLAUDE, memory=True))
    )

    assert len(rows) == 1
    assert (
        "instruction files AGENTS.md (481,155 bytes) and .claude/CLAUDE.md (2,048 bytes) "
        "are loaded on every turn. If this chat runs short of room, open it outside this "
        "folder, or shorten those files." in rows[0]
    )


# ── a real dashboard turn ─────────────────────────────────────────────────────


def _loaded_provider(project: Path) -> type[_Provider]:
    """The provider class a scripted turn builds: its first reading is already there."""
    return type(
        "_LoadedProvider", (_Provider,), {"project": str(project), "reading": (_LOADED, _WINDOW)}
    )


@pytest.mark.asyncio
async def test_a_first_turn_that_fails_still_shows_the_row(loaded_folder):
    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Looking at the build."),
                Raise(RuntimeError("the backend went away")),
            ],
            provider=_loaded_provider(loaded_folder),
        )
    )

    notices = [row["content"] for row in record.rows("notice")]
    assert _LOADED_NOTICE in notices


@pytest.mark.asyncio
async def test_the_row_lands_as_the_first_reading_arrives(loaded_folder):
    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Looking at the build."),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
            provider=_loaded_provider(loaded_folder),
        )
    )

    rows = [row for row in record.history_rows if row["role"] in ("notice", "assistant")]
    assert [(row["role"], row["content"]) for row in rows] == [
        ("notice", _LOADED_NOTICE),
        ("assistant", "Looking at the build."),
    ]


@pytest.mark.asyncio
async def test_a_reading_that_comes_only_after_the_last_event_is_judged_at_the_end(
    loaded_folder,
):
    provider = type("_LateProvider", (_Provider,), {"project": str(loaded_folder)})

    def reading_arrives(_ctx: Any) -> None:
        provider.reading = (_LOADED, _WINDOW)

    record = await run_turn(
        TurnScript(
            events=[AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."), Do(reading_arrives)],
            provider=provider,
        )
    )

    assert _LOADED_NOTICE in [row["content"] for row in record.rows("notice")]


@pytest.mark.asyncio
async def test_a_first_turn_that_raises_before_any_event_still_shows_the_row(loaded_folder):
    record = await run_turn(
        TurnScript(
            events=[Raise(RuntimeError("the backend went away"))],
            provider=_loaded_provider(loaded_folder),
        )
    )

    assert _LOADED_NOTICE in [row["content"] for row in record.rows("notice")]
