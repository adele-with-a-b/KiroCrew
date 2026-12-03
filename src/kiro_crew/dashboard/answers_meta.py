"""The answering mode's fold on a person's sent row: ``meta.answers``.

When the person sends the answers an app's card collected (the dashboard's
answering mode, ``website/src/linkPreview/answering/``), the dashboard folds the
row as "N answers sent" with the app's name, and the full message opens behind
"Show full message". The row's content and the turn's input stay the whole text.

The fold is Crew's words over the person's own send, so it is kept only on a
person's send (never an app token's or an agent's, which could otherwise fold a
row it wrote to look like the person's answers), and only in its one shape: a
whole ``count`` from 1 to :data:`MAX_ANSWERS` and a short ``app`` name. Anything
else is dropped, and the row renders as a plain message.

The fold may also name the labels the message answers, as ``items``: each one's
``message`` (``{ts, id?}``), its label ``text`` and the ``words`` of its answer,
from which the dashboard draws "You: <words>" after each label again after a
reload (``answerMarksStore.ts``). An item is kept only in that shape and only when
the text of its row holds its words, at most ``count`` of them and
:data:`MAX_ANSWER_MARKS`; the others are dropped, and the fold stays.
"""

from __future__ import annotations

from typing import Any

#: The row meta key the dashboard reads (``answersFold.ts``).
ANSWERS_META_KEY = "answers"
#: Most answers one send may count.
MAX_ANSWERS = 999
#: Longest app name the fold shows.
MAX_APP_CHARS = 64
#: Most labels one row's fold names (``MAX_ANSWER_MARKS`` in ``answerMarksStore.ts``).
MAX_ANSWER_MARKS = 50
#: Longest message id or label text an item names (``MAX_STEP_TEXT_CHARS``).
MAX_ITEM_ID_CHARS = 128
#: Longest answer words an item holds (``MAX_MARK_WORDS_CHARS``).
MAX_ITEM_WORDS_CHARS = 200


def _short(raw: Any, most: int) -> str | None:
    return raw if isinstance(raw, str) and 1 <= len(raw) <= most else None


def _item(raw: Any, text: str) -> dict[str, Any] | None:
    """One item in its one shape, its words in ``text``; else None."""
    if not isinstance(raw, dict) or not isinstance(raw.get("message"), dict):
        return None
    ts = _short(raw["message"].get("ts"), MAX_ITEM_ID_CHARS)
    label = _short(raw.get("text"), MAX_ITEM_ID_CHARS)
    words = _short(raw.get("words"), MAX_ITEM_WORDS_CHARS)
    if ts is None or label is None or words is None or words not in text:
        return None
    mid = _short(raw["message"].get("id"), MAX_ITEM_ID_CHARS)
    message = {"ts": ts, "id": mid} if mid is not None else {"ts": ts}
    return {"message": message, "text": label, "words": words}


def answers_meta(raw: Any, *, person_send: bool, text: str = "") -> dict[str, Any] | None:
    """The fold to keep on the row, or None to drop it. ``text`` is the sent
    message, which every kept item's words must occur in."""
    if not person_send or not isinstance(raw, dict):
        return None
    count = raw.get("count")
    app = raw.get("app")
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_ANSWERS:
        return None
    if not isinstance(app, str):
        return None
    name = "".join(ch for ch in app if ch.isprintable()).strip()
    if not name or len(name) > MAX_APP_CHARS:
        return None
    folded: dict[str, Any] = {"count": count, "app": name}
    raw_items = raw.get("items")
    if isinstance(raw_items, list):
        items = [it for it in (_item(r, text) for r in raw_items[:MAX_ANSWERS]) if it is not None]
        if items:
            folded["items"] = items[: min(count, MAX_ANSWER_MARKS)]
    return folded


def fold_answers_meta(user_meta: dict[str, Any], *, person_send: bool, text: str = "") -> None:
    """Replace a send's raw ``answers`` meta with the fold to keep, or drop it."""
    folded = answers_meta(user_meta.pop(ANSWERS_META_KEY, None), person_send=person_send, text=text)
    if folded is not None:
        user_meta[ANSWERS_META_KEY] = folded


def answers_of(meta: object, *, person_send: bool, text: str) -> dict[str, dict[str, Any]]:
    """``{"answers": fold}`` to carry from *meta* onto a row, frame or queue entry, or ``{}``.

    Every road a send takes after the send handler's gate -- a steer into the
    running turn, a queued or held entry, the row a drain writes -- carries the
    fold through this, so each sink checks it again with the same rule and the
    same bounds, and *person_send* says whose send the sink is writing. *text*
    is the text that sink stores: an item is kept only when it holds its words.
    """
    raw = meta.get(ANSWERS_META_KEY) if isinstance(meta, dict) else None
    folded = answers_meta(raw, person_send=person_send, text=text)
    return {ANSWERS_META_KEY: folded} if folded is not None else {}


__all__ = [
    "ANSWERS_META_KEY",
    "MAX_ANSWERS",
    "MAX_ANSWER_MARKS",
    "MAX_APP_CHARS",
    "answers_meta",
    "answers_of",
    "fold_answers_meta",
]
