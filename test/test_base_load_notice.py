"""The notice on a new conversation whose first usage reading already fills its window
past the chat's compaction threshold (``chat_turn.base_load_notice``)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.config.sections_defaults import DEFAULT_AUTOCOMPACT_PCT
from kiro_crew.dashboard import chat_runner

#: The two first readings the notice was built for: a worker opened in a folder whose
#: instruction file is 481,155 bytes, and the same worker opened outside it.
_LOADED, _UNLOADED, _WINDOW, _FILE_BYTES = 266_664, 80_103, 300_000, 481_155

_LOADED_NOTICE = (
    "ℹ This chat used 266,664 of its 300,000 tokens on its first turn. This folder's "
    "instruction file AGENTS.md (481,155 bytes) is part of every turn's context, and "
    "compacting cannot free that space, so the chat will soon run out of room. To fix "
    "it, open the chat outside this folder, or shorten that file."
)


def _turn(
    project: Path,
    used: int,
    window: int = _WINDOW,
    *,
    is_new: bool = True,
    resumed: bool = False,
    session_id: str = "conversation-1",
    slot: SimpleNamespace | None = None,
    threshold: float = DEFAULT_AUTOCOMPACT_PCT,
) -> SimpleNamespace:
    client = SimpleNamespace(
        context_window_tokens=lambda: window,
        context_used_tokens=lambda: used,
        cwd=str(project),
        session_id=session_id,
    )
    sessions = SimpleNamespace(effective_autocompact_pct=lambda key: threshold)
    return SimpleNamespace(
        is_new=is_new,
        resumed=resumed,
        client=client,
        slot=slot or SimpleNamespace(key="slot-1", _session_notice_marks=[]),
        state=SimpleNamespace(sessions=sessions),
        session_key="slot-1",
    )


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
    await chat_runner._notice_base_load(_turn(loaded_folder, _LOADED))

    assert rows == [_LOADED_NOTICE]


@pytest.mark.asyncio
async def test_a_chat_that_starts_with_room_says_nothing(rows, loaded_folder):
    await chat_runner._notice_base_load(_turn(loaded_folder, _UNLOADED))

    assert rows == []


@pytest.mark.asyncio
async def test_the_rule_is_the_chats_own_compaction_threshold(rows, loaded_folder):
    # 266,664 of 300,000 is 88.9%: under a threshold of 90 compacting still makes room.
    await chat_runner._notice_base_load(_turn(loaded_folder, _LOADED, threshold=90.0))
    await chat_runner._notice_base_load(_turn(loaded_folder, _UNLOADED, threshold=25.0))

    assert len(rows) == 1 and rows[0].startswith("ℹ This chat used 80,103 of its 300,000")


@pytest.mark.asyncio
@pytest.mark.parametrize("used, window", [(_LOADED, 0), (0, _WINDOW)])
async def test_no_window_or_no_reading_shows_nothing(rows, loaded_folder, used, window):
    await chat_runner._notice_base_load(_turn(loaded_folder, used, window))

    assert rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("is_new, resumed", [(False, False), (True, True)])
async def test_only_a_new_conversations_first_reading_is_read(rows, loaded_folder, is_new, resumed):
    await chat_runner._notice_base_load(
        _turn(loaded_folder, _LOADED, is_new=is_new, resumed=resumed)
    )

    assert rows == []


@pytest.mark.asyncio
async def test_a_folder_with_no_instruction_file_shows_nothing(rows, tmp_path):
    (tmp_path / "README.md").write_bytes(b"x" * _FILE_BYTES)

    await chat_runner._notice_base_load(_turn(tmp_path, _LOADED))

    assert rows == []


@pytest.mark.asyncio
async def test_each_conversation_shows_it_once(rows, loaded_folder):
    slot = SimpleNamespace(key="slot-1", _session_notice_marks=[])
    for conversation in ("first", "first", "second"):
        await chat_runner._notice_base_load(
            _turn(loaded_folder, _LOADED, session_id=conversation, slot=slot)
        )

    assert rows == [_LOADED_NOTICE, _LOADED_NOTICE]


@pytest.mark.asyncio
async def test_a_file_that_only_imports_counts_the_imported_one(rows, tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "rules.md").write_bytes(b"y" * 12_345)
    (tmp_path / "CLAUDE.md").write_text("@docs/rules.md\n\n", encoding="utf-8")

    await chat_runner._notice_base_load(_turn(tmp_path, _LOADED))

    assert len(rows) == 1
    assert "instruction file docs/rules.md (12,345 bytes) is part" in rows[0]


@pytest.mark.asyncio
async def test_each_file_is_named_once_with_its_size(rows, loaded_folder):
    # CLAUDE.md imports AGENTS.md, already counted; .claude/CLAUDE.md is a file of its own.
    (loaded_folder / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    (loaded_folder / ".claude").mkdir()
    (loaded_folder / ".claude" / "CLAUDE.md").write_bytes(b"z" * 2_048)

    await chat_runner._notice_base_load(_turn(loaded_folder, _LOADED))

    assert len(rows) == 1
    assert (
        "instruction files AGENTS.md (481,155 bytes) and .claude/CLAUDE.md (2,048 bytes) "
        "are part of every turn's context" in rows[0]
    )
    assert rows[0].endswith("or shorten those files.")
