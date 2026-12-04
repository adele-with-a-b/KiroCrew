"""A consolidation pass freezes its span without holding the event loop for the span's size.

``_consolidate`` deep-copies the rows its snapshot returned, because a transcript cache
can share a row's dictionaries with an editor that changes them in place on the loop.
So the copy stays ON the loop, never in a worker thread: 64 whole rows per
``copy.deepcopy`` call, with one yield to the loop between calls.

Most tests drive the real ``_consolidate`` over a ``ConversationLog`` whose snapshot
returns rows the test owns, and stop before the model; a loop task the test controls
counts the yields it is given. The edit tests run the whole pass over a real
transcript with a stub model, and an editor that runs on the loop between two slices.
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.history_consolidation import _CONSOLIDATION_REFUSED, _CONSOLIDATION_STALE
from kiro_crew.history_consolidation_span import PrefsWindow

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
    tmp_path,
    rows: list[dict],
    *,
    ticker: _Ticker | None = None,
    outcome_is: Any = _CONSOLIDATION_REFUSED,
) -> list[dict]:
    """Run ``_consolidate`` over *rows* up to its retry gate; return the span it froze.

    The retry gate refuses, so the pass stops right after the freeze with no model
    turn. The frozen span is read back through ``_prompt_rows``, which the pass hands
    the frozen rows to before the gate; the wrapper below records them in order. An
    empty span returns before the gate, so its caller passes ``outcome_is=None``.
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
            "kiro_crew.history_consolidation._prompt_rows",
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
    assert outcome is outcome_is
    turn.assert_not_awaited()
    return captured.get("frozen", [])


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


#: A span of three slices (64, 64 and 2 rows) for the tests that run the whole pass.
SPAN = 130
EDITED = "edited while the pass froze its span"


def _edit_row_on_the_loop(log: ConversationLog, index: int) -> None:
    """The editor's shape: change a cached row in place on the loop, then rewrite.

    ``rewrite_session`` keeps ``rotation_generation`` as it was, so only the
    transcript compare after the model can tell this edit from no edit.
    """
    with history_mod.allow_on_loop_persist():
        rows = log.read_messages(KEY)
        rows[index]["content"] = EDITED
        log.rewrite_session(KEY, rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("index", "cached", "outcome_is", "prompted"),
    [
        (10, True, _CONSOLIDATION_STALE, False),
        (100, True, None, True),
        (100, False, _CONSOLIDATION_STALE, False),
    ],
    ids=["a-row-already-copied", "a-row-not-yet-copied", "a-row-the-snapshot-read-from-the-file"],
)
async def test_an_edit_between_slices_is_judged_by_what_the_pass_froze(
    tmp_path, index: int, cached: bool, outcome_is: Any, prompted: bool
) -> None:
    """An editor changes one row on the loop between the freeze's first two slices.

    When the snapshot is served from the message cache, its rows are the dicts the
    editor changes. A row of the first slice was already copied: the model reads the
    old text, the transcript differs from it, and the check after the model
    refuses the pass. A row of a later slice is copied with the edit: the model reads
    the current text, the transcript still matches, and the pass is accepted and
    marked. When the snapshot was read from the file, the editor changes other dicts,
    so the model reads the old text and the pass is refused wherever the row sits.
    """
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        for i in range(SPAN):
            log.append(KEY, "user" if i % 2 == 0 else "assistant", f"m{i}")
    c = _consolidator(log)
    acquire = c._acquire_consolidation_lease

    def acquire_then_read(key: str) -> Any:
        """Take the lease, then read the transcript as an open chat would: the cache warms."""
        lease = acquire(key)
        if cached:
            log.read_messages(KEY)
        return lease

    calls = 0

    def deepcopy_then_edit(value: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            asyncio.get_running_loop().call_soon(_edit_row_on_the_loop, log, index)
        return copy.deepcopy(value)

    turn = AsyncMock(return_value={"history_entry": "x"})
    hooked = SimpleNamespace(deepcopy=deepcopy_then_edit)
    with (
        patch("kiro_crew.history_consolidation.copy", hooked),
        patch.object(c, "_acquire_consolidation_lease", side_effect=acquire_then_read),
        patch.object(c, "_call_llm", turn),
    ):
        outcome = await c._consolidate(KEY, include_history=True)
    assert calls == 3
    assert outcome is outcome_is
    assert (EDITED in turn.await_args.args[0]) is prompted
    assert log.unconsolidated_count(KEY) == (SPAN if outcome_is else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "yields"), [(64, 0), (65, 1)])
async def test_a_slice_holds_64_rows_and_the_65th_waits_one_loop_turn(
    tmp_path, count: int, yields: int
) -> None:
    """A span of exactly one slice is copied in one hold; one row more takes one yield."""
    ticker = _Ticker()
    seen: list[int] = []
    rows = _rows(count)
    expected = copy.deepcopy(rows)
    for row in rows:
        row["meta"] = {"probe": _Probe(ticker, seen)}
    frozen = await _freeze_through_the_pass(tmp_path, rows, ticker=ticker)
    assert len(seen) == count
    assert len(set(seen[:64])) == 1, "the first 64 rows were not copied in one hold"
    assert sum(1 for a, b in zip(seen, seen[1:]) if b > a) == yields
    assert [{k: v for k, v in row.items() if k != "meta"} for row in frozen] == expected


@pytest.mark.asyncio
async def test_an_empty_span_freezes_nothing_and_calls_no_model(tmp_path) -> None:
    """No rows: nothing is copied or judged, and the pass returns before its retry gate."""
    frozen = await _freeze_through_the_pass(tmp_path, [], outcome_is=None)
    assert frozen == []


class _Chunked(Exception):
    """Raised where the pass starts to chunk its prefs window: the window has a row to prompt."""


def _rows_ending_in_notices(last_prompted: int) -> list[dict]:
    """Prompt rows 0-59, then display-only notices except one prompt row at *last_prompted*."""
    rows = _rows(SPAN)
    for i in range(60, SPAN):
        if i != last_prompted:
            rows[i] = {"role": "notice", "content": f"n{i}", "ts": f"t{i}"}
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("last_prompted", "prefs_skip", "chunked"),
    [(63, 63, True), (63, 64, False), (64, 62, True), (64, 64, True), (64, 65, False)],
)
async def test_a_prefs_window_of_notices_only_stops_before_the_model_at_a_slice_edge(
    tmp_path, last_prompted: int, prefs_skip: int, chunked: bool
) -> None:
    """The last prompted row ends the first slice (63) or opens the second (64).

    Display-only rows sit on both sides of the window's start. A window that holds
    only display-only rows returns with nothing prompted; a window that holds the
    prompted row goes on to be chunked.
    """
    log = _log(tmp_path)
    c = _consolidator(log)
    rows = _rows_ending_in_notices(last_prompted)
    window = PrefsWindow(start=prefs_skip)
    with (
        patch.object(log, "snapshot_for_consolidation", return_value=(rows, len(rows), 0, 0)),
        patch.object(c, "retry_eligible", return_value=True),
        patch.object(c, "_call_llm", new_callable=AsyncMock) as turn,
        patch("kiro_crew.history_consolidation._consolidation_chunk", side_effect=_Chunked),
    ):
        if chunked:
            with pytest.raises(_Chunked):
                await c._consolidate(KEY, include_history=False, prefs_window=window)
        else:
            assert await c._consolidate(KEY, include_history=False, prefs_window=window) is None
    turn.assert_not_awaited()
    assert window.end == len(rows)
