"""A consolidation pass freezes its span without holding the event loop for the span's size.

``_consolidate`` deep-copies the rows its snapshot returned, because a transcript cache
can share a row's dictionaries with an editor that changes them in place on the loop.
The copy runs on the loop, one whole row at a time, in bounded slices with a yield
between them. Each test drives the real ``_consolidate`` over a ``ConversationLog``
whose snapshot returns rows the test owns; the model is never called. A loop task the
test controls counts the yields it is given.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.history_consolidation import _CONSOLIDATION_REFUSED

KEY = "dashboard:chat-freeze"
#: More rows than one freeze slice holds, so the span takes several slices.
ROWS = 300


class _Ticker:
    """A loop task that counts each turn of the loop it is given, until stopped."""

    def __init__(self) -> None:
        self.ticks = 0
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            self.ticks += 1
            await asyncio.sleep(0)

    def start(self) -> None:
        self._task = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        self._stop.set()
        assert self._task is not None
        await self._task


class _Probe:
    """A value whose deep copy records how many loop turns the ticker had been given."""

    def __init__(self, ticker: _Ticker, seen: list[int]) -> None:
        self._ticker = ticker
        self._seen = seen

    def __deepcopy__(self, memo: dict) -> _Probe:
        self._seen.append(self._ticker.ticks)
        return _Probe(self._ticker, self._seen)


def _log(tmp_path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        log.append(KEY, "user", "seed")
    return log


def _consolidator(log: ConversationLog) -> HistoryConsolidator:
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    return HistoryConsolidator(
        log=log, memory=memory, migrated=True, history_idle_secs=0, sessions=None
    )


def _rows(count: int = ROWS, **extra: Any) -> list[dict]:
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}", "ts": f"t{i}", **extra}
        for i in range(count)
    ]


async def _freeze_through_the_pass(
    tmp_path, rows: list[dict], *, ticker: _Ticker | None = None
) -> list[dict]:
    """Run ``_consolidate`` over *rows* up to its retry gate; return the span it froze.

    The retry gate refuses, so the pass stops right after the freeze with no model
    turn. The frozen span is read back through ``_prompt_rows``, which the pass hands
    the frozen rows to before the gate; the wrapper below records them in order.
    """
    log = _log(tmp_path)
    c = _consolidator(log)
    snapshot = (rows, len(rows), 0, 0)
    captured: dict[str, list[dict]] = {}

    def refuse(key: str, message_count: int | None = None) -> bool:
        return False

    with (
        patch.object(log, "snapshot_for_consolidation", return_value=snapshot),
        patch.object(c, "retry_eligible", side_effect=refuse),
        patch.object(c, "_call_llm", new_callable=AsyncMock) as turn,
        patch(
            "kiro_crew.history_consolidation_pass._prompt_rows",
            side_effect=_recording_prompt_rows(captured),
        ),
    ):
        if ticker is not None:
            ticker.start()
        try:
            outcome = await c._consolidate(KEY)
        finally:
            if ticker is not None:
                await ticker.stop()
    assert outcome is _CONSOLIDATION_REFUSED
    turn.assert_not_awaited()
    return captured["frozen"]


def _recording_prompt_rows(captured: dict[str, list[dict]]):
    """``_prompt_rows`` that also records, in order, every row it was handed."""
    from kiro_crew.history_consolidation_span import _prompt_rows

    def record(messages: list[dict]) -> list[dict]:
        captured.setdefault("frozen", []).extend(messages)
        return _prompt_rows(messages)

    return record


@pytest.mark.asyncio
async def test_a_long_span_lets_a_loop_task_tick_while_it_is_frozen(tmp_path) -> None:
    """The freeze yields to the loop between slices, so the ticker runs during it."""
    ticker = _Ticker()
    seen: list[int] = []
    rows = _rows(meta=None)
    for row in rows:
        row["meta"] = {"probe": _Probe(ticker, seen)}
    await _freeze_through_the_pass(tmp_path, rows, ticker=ticker)
    assert len(seen) == ROWS
    assert seen[-1] > seen[0], f"the loop never ran during the freeze: {seen[0]}..{seen[-1]}"


@pytest.mark.asyncio
async def test_an_unchanged_chat_freezes_the_same_rows(tmp_path) -> None:
    """Every row comes through, in order, equal to the snapshot's and not the same object."""
    rows = _rows()
    expected = copy.deepcopy(rows)
    frozen = await _freeze_through_the_pass(tmp_path, rows)
    assert frozen == expected
    assert all(a is not b for a, b in zip(frozen, rows, strict=True))


class _EditOnCopy:
    """A value whose deep copy schedules *edit* on the loop's next turn, once."""

    def __init__(self, edit) -> None:
        self._edit = edit

    def __deepcopy__(self, memo: dict) -> _EditOnCopy:
        if self._edit is not None:
            asyncio.get_running_loop().call_soon(self._edit)
            self._edit = None
        return _EditOnCopy(None)


class _EditSeen:
    """A value whose deep copy records whether the edit had already run."""

    def __init__(self, edits: list[str], seen: list[bool]) -> None:
        self._edits = edits
        self._seen = seen

    def __deepcopy__(self, memo: dict) -> _EditSeen:
        self._seen.append(bool(self._edits))
        return _EditSeen(self._edits, self._seen)


@pytest.mark.asyncio
async def test_a_row_changed_mid_freeze_is_never_half_copied(tmp_path) -> None:
    """An editor changes a later row's two fields in one loop step while the freeze runs.

    The edit is scheduled from inside the copy of the first row, so it runs at the
    first turn the loop gets after that. The later row is copied whole: both fields
    new if the edit ran before that row was copied, both old if it ran after, never
    one of each.
    """
    rows = _rows()
    target = rows[ROWS - 1]
    edits: list[str] = []
    copied_after_edit: list[bool] = []

    def edit() -> None:
        target["content"], target["ts"] = "edited", "edited-ts"
        edits.append("done")

    rows[0]["meta"] = {"trigger": _EditOnCopy(edit)}
    target["meta"] = {"seen": _EditSeen(edits, copied_after_edit)}
    frozen = await _freeze_through_the_pass(tmp_path, rows)
    assert edits == ["done"]
    assert len(copied_after_edit) == 1
    want = ("edited", "edited-ts") if copied_after_edit[0] else ("m299", "t299")
    last = frozen[-1]
    assert (last["content"], last["ts"]) == want
