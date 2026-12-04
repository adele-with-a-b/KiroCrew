"""Whether a chat waits on its owner: each sidebar row's ``needs_you`` summary.

``SlotProjection.to_dict`` puts it on every row, beside ``pending_approval``,
``needs_input`` and ``has_options``, so it rides the same ``slots`` frames and
diffs. ``None`` means nothing in the chat waits on the owner. Otherwise it is
``{count, oldest_ts, first_words, row_id, kinds, ask_ids}``: how many asks are
open; when the oldest began, in epoch seconds; that ask's first words,
display-clean, redacted and at most :data:`FIRST_WORDS_MAX` characters (``""``
when the ask has none); the ``meta.mid`` of the transcript row holding it,
``None`` when no row does; which of :data:`KINDS` are open, in that order; and
one id per open ask, sorted, so the list changes only when the set of asks
does. ``count`` is the number of ids (:func:`needs_you_of`), so the two cannot
disagree.

An ask's id names the ask, never its words, and is the same on every pass for
the same ask: ``approval:<request id>`` (redacted as the approval card's
``request_id`` is), ``question:<card id>``, ``label:<label>`` for a labelled
question whether the newest reply or an app's store holds it, and
:data:`OPTIONS_ASK_ID` for an options line no label answers. A store's second
waiting record of a label (a label used again) is ``label:<label>#2``, and so
on (:func:`label_ask_id`).

What counts, and what clears it:

* ``approval`` -- each tool approval still pending: the slot's own futures,
  matched to their permission rows, and the coordinator records the state holds
  for the slot. Deciding one removes it. A Crew Mode worker's approval is
  decided only on its conductor's approval card, so while that conductor is a
  row of the list the approval counts on the conductor's row instead
  (:func:`settle_crew_rows`).
* ``question`` -- each question card still open (``_question_pending``, the
  record ``needs_input`` reads); its words are the card's first question.
  Answering or withdrawing it removes it.
* ``options`` / ``labelled`` -- the newest finished reply ends in an
  ``[OPTIONS: ...]`` line, or has lines that open, after list, heading or
  emphasis marks, with a question label: ``Q``, digits and one lower-case
  letter in square brackets, like ``[Q7a]``. Each distinct label is one ask; an
  options line is one ask when the reply has no label (with labels, the options
  answer them). Lines in a code block or a quote never count, and only the
  newest reply is read (the newest-reply-only decision in docs/decisions).
  They count while no turn runs, the last turn was not interrupted and the
  reply is inside the options cutoff, and only when a PERSON started the turn
  that wrote it: the newest
  ``user`` row before the reply carries ``history.HUMAN_TURN_META_KEY``. Input
  rows the gateway writes itself (a nudge, an inject, a sub-agent event) carry
  that person's turn on. A reply to another session's send, to an app or to any
  other unmarked row asks the owner nothing, and a Crew Mode worker never asks
  the person (its questions go to its conductor), so on a worker's row these
  two kinds never count. The owner's next message is a newer row, so it clears
  them.
* ``labelled`` from an app's store -- on this fork, when an installed app
  declares a store of waiting asks and that store knows the chat
  (``dashboard/waiting_asks_store.py``), the chat's labelled questions are the
  store's waiting records, not the newest reply's labels
  (:func:`store_view`; the fork's decision entry on labelled questions). A
  record counts until it is answered, withdrawn, expired or set aside, whoever
  started the turn and while a turn runs. The newest reply's own labels count
  only for the one reply the store has not read yet. A chat the store does not
  know, and every chat when there is no store, reads as above.
* With ``dashboard.needs_you_count_labelled`` off (:func:`counts_labelled`) no
  ``labelled`` ask counts on either road; an options line then counts as in a
  reply with no label, and the other kinds are unchanged.

Nothing is stored: the field is derived on each projection from the
transcript and the in-memory approval and question state the row already
reads, so after a gateway restart it says what the restored chat still asks.
A reply's labels and words are read inside the row summary (``slot_row_memo``),
memoized on the transcript tail, so an unchanged chat costs a compare; who
started its turn is read only while its ask is open, from the roles and markers
of at most :data:`STARTER_SCAN_ROWS` rows.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from kiro_crew.constants import _FenceWalk
from kiro_crew.history_schema import transcript_sort_key
from kiro_crew.preview_text import speech_preview

logger = logging.getLogger(__name__)

#: The row field.
FIELD = "needs_you"

KIND_APPROVAL = "approval"
KIND_QUESTION = "question"
KIND_OPTIONS = "options"
KIND_LABELLED = "labelled"
#: Every kind, in the order a row lists them.
KINDS = (KIND_APPROVAL, KIND_QUESTION, KIND_OPTIONS, KIND_LABELLED)

#: The most characters ``first_words`` holds, its "…" included.
FIRST_WORDS_MAX = 80

#: The id of an options line no label answers: fixed, so a later reply that
#: offers options again is the same ask.
OPTIONS_ASK_ID = "options"

#: How many rows older than a reply are read to find the row that started its
#: turn. A reply whose starter is further back is not read as the owner's.
STARTER_SCAN_ROWS = 200

_QUOTE_RE = re.compile(r" {0,3}>")
_LABEL_RE = re.compile(
    r" {0,3}(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?(?:#{1,6}[ \t]+)?"
    r"(?:(?P<em>\*\*|__|\*|_)[ \t]*)?\[(?P<label>Q\d{1,9}[a-z])\](?!\()"
)
_PARAGRAPH_RE = re.compile(r"\n[ \t]*\n")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")


class Ask(NamedTuple):
    """One open ask, or several of one reply that share its time and words."""

    kinds: tuple[str, ...]
    #: One id per ask this stands for: how many it stands for is how many ids.
    ids: tuple[str, ...]
    ts: float
    words: str
    row_id: str | None
    #: When each id's ask began, in the order of ``ids``; empty when all began at ``ts``.
    since: tuple[float, ...] = ()


class ReplyAsk(NamedTuple):
    """What the newest reply asks, read with the row summary."""

    #: The reply row's stamp.
    ts: str
    #: Its distinct question labels, in order.
    labels: tuple[str, ...]
    #: Whether it ends in an ``[OPTIONS:]`` line.
    options: bool
    #: Display-clean and redacted.
    words: str
    row_id: str | None
    #: How many rows of the summarized list follow the reply.
    back: int


def question_labels(text: str) -> list[tuple[str, str]]:
    """Each distinct question label opening a line of *text*, with that line as words.

    The words are the line from the label on, the label without its brackets
    and any emphasis that opened before it kept, so markdown stripping closes it.
    """
    if "[Q" not in text:
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    # The control-tag strip's own walker: a fence line, the code inside and
    # everything after a fence it cannot read are code.
    fence = _FenceWalk()
    for line in text.splitlines():
        was_inside = fence.inside
        fence.feed(line)
        if was_inside or fence.inside or _QUOTE_RE.match(line):
            continue
        match = _LABEL_RE.match(line)
        if match is None or match.group("label") in seen:
            continue
        label = match.group("label")
        seen.add(label)
        rest = line[match.end() :].strip()
        out.append((label, f"{match.group('em') or ''}{label} {rest}".rstrip()))
    return out


def options_words(body: str, redact: Callable[[str], str]) -> str:
    """The words an ``[OPTIONS:]`` ask is shown by: *body* is the reply without that line.

    Its last paragraph, from the last sentence there that asks a question, or
    the whole paragraph when none does. Each line is redacted before the lines
    are joined, as :func:`_tool_words` redacts each part.
    """
    paragraphs = [part for part in _PARAGRAPH_RE.split(body) if part.strip()]
    if not paragraphs:
        return ""
    lines = (redact(line) for line in paragraphs[-1].splitlines())
    sentences = _SENTENCE_END_RE.split(" ".join(" ".join(lines).split()))
    asked = [index for index, sentence in enumerate(sentences) if sentence.endswith("?")]
    return " ".join(sentences[asked[-1] if asked else 0 :])


def clean_words(text: str, redact: Callable[[str], str]) -> str:
    """*text* as one display line: markdown stripped, then redacted, then cut.

    The roster's one-line quote (``speech_preview``), cut one short so its "…"
    keeps the whole at :data:`FIRST_WORDS_MAX`.
    """
    return speech_preview(text, redact, FIRST_WORDS_MAX - 1)


def reply_ask_of(
    message: Mapping[str, Any],
    text: str,
    *,
    back: int,
    options: bool,
    redact: Callable[[str], str],
    strip_options: Callable[[str], str],
) -> ReplyAsk | None:
    """What reply *message* (its *text*, *back* rows from the end) asks, or ``None``."""
    labels = question_labels(text)
    if not labels and not options:
        return None
    # circular import: the state facade imports the row summary, which imports this.
    from kiro_crew.dashboard.state import row_mid

    raw = labels[0][1] if labels else options_words(strip_options(text), redact)
    return ReplyAsk(
        ts=str(message.get("ts") or ""),
        labels=tuple(label for label, _ in labels),
        options=options,
        words=clean_words(raw, redact),
        row_id=row_mid(message),
        back=back,
    )


def started_by_person(
    rows: Sequence[Mapping[str, Any]],
    reply: ReplyAsk,
    is_system_notice: Callable[[str, dict], bool],
) -> bool:
    """Whether a person started the turn that wrote *reply*, read from the rows before it.

    Walking back from the reply, the first ``user`` row decides, read with the
    lesson gate's classifier (``memory_origin_gate.classify_turn``): a person's
    row (``HUMAN_TURN_META_KEY``) is ``True``, any other (another session's
    send, an app's, a wake) is ``False``. Every other row carries the turn on.
    No such row within :data:`STARTER_SCAN_ROWS` is ``False``.
    """
    # Imported here: the gate loads the memory store's modules, which a row
    # needs only once its reply asks something.
    from kiro_crew.memory_origin_gate import TURN_HUMAN, classify_turn

    newest = len(rows) - 1 - reply.back
    for index in range(newest - 1, max(newest - 1 - STARTER_SCAN_ROWS, -1), -1):
        message = rows[index]
        meta = message.get("meta")
        if message.get("role") == "user" and not is_system_notice(
            "user", meta if isinstance(meta, dict) else {}
        ):
            return classify_turn(message) == TURN_HUMAN
    return False


def ask_epoch(stamp: Any) -> float | None:
    """A transcript stamp as epoch seconds, ``None`` when it does not parse."""
    if not isinstance(stamp, str) or not stamp:
        return None
    bucket, seconds = transcript_sort_key(stamp)
    return float(seconds) if bucket == 0 else None


def label_ask_id(label: str, nth: int = 1) -> str:
    """The id of labelled question *label*, the *nth* of that label in a chat's store.

    The first is ``label:<label>`` wherever it is read, so a store ask and the
    newest reply's ask of the same label share one id.
    """
    return f"label:{label}" if nth == 1 else f"label:{label}#{nth}"


def counts_labelled() -> bool:
    """Whether a labelled question counts: the ``dashboard.needs_you_count_labelled`` switch.

    Read from the config snapshot in memory, never a file. No snapshot yet, or
    one without the key, counts, the key's default. The two roads a labelled
    question takes (:func:`store_view`, :func:`reply_asks`) ask here and no
    other code asks the key, so every reader of the value follows one answer.
    """
    from kiro_crew.config import live

    dashboard = getattr(live.snapshot(), "dashboard", None)
    return getattr(dashboard, "needs_you_count_labelled", True) is not False


def _approval_id(request_id: Any, redact: Callable[[str], str]) -> str:
    # Redacted as the approval card's ``request_id`` is, so the two name it alike.
    return f"approval:{redact(str(request_id or ''))}"


def _tool_words(tool: Any, purpose: Any, redact: Callable[[str], str]) -> str:
    # Each part redacted alone, as the approval card redacts it: a pattern held to
    # a line's start (``key=value``) misses a credential the join moves off it.
    tool_text = redact(str(tool or "").strip())
    purpose_text = redact(str(purpose or "").strip())
    if tool_text and purpose_text:
        return f"{tool_text} · {purpose_text}"
    return tool_text or purpose_text


def pending_permission_rows(
    slot: Any,
    rows: Sequence[Mapping[str, Any]],
    parse_cls_meta: Callable[[str], dict | None],
) -> list[tuple[Mapping[str, Any], dict, str, str]]:
    """The permission rows of the slot's own live approvals, newest first.

    ``(row, meta, request_id, request_mid)``, one per request. A row counts only
    while its future is open and its delivery is the one the future was raised
    for, so a stale unresolved row from an earlier turn describes nothing.
    """
    futures = slot._approval_futures
    live = sum(1 for future in futures.values() if not future.done())
    found: list[tuple[Mapping[str, Any], dict, str, str]] = []
    if not live:
        return found
    seen: set[str] = set()
    for message in reversed(rows):
        if message.get("role") != "permission":
            continue
        meta = parse_cls_meta(message.get("cls") or "") or {}
        if meta.get("resolved"):
            continue
        request_id = meta.get("approval_id", meta.get("request_id", ""))
        if not isinstance(request_id, str) or request_id in seen:
            continue
        future = futures.get(request_id)
        if future is None or future.done():
            continue
        request_mid = slot.approval_instance(request_id, message)
        if not request_mid:
            continue
        seen.add(request_id)
        found.append((message, meta, request_id, request_mid))
        if len(found) >= live:
            break
    return found


def approval_asks(
    slot: Any,
    permission_rows: Sequence[tuple[Mapping[str, Any], dict, str, str]],
    coordinator_pending: Iterable[Mapping[str, Any]],
    *,
    fallback_ts: float,
    redact: Callable[[str], str],
) -> list[Ask]:
    """One ask per pending approval of *slot*: its own futures, then coordinator records.

    A live future with no permission row still counts, at *fallback_ts* and with
    no words, so an approval is never left out; its id is its future's key.
    """
    asks = [
        Ask(
            (KIND_APPROVAL,),
            (_approval_id(request_id, redact),),
            _or(ask_epoch(message.get("ts")), fallback_ts),
            clean_words(
                _tool_words(message.get("content"), meta.get("tool_purpose"), redact), redact
            ),
            request_mid,
        )
        for message, meta, request_id, request_mid in permission_rows
    ]
    live = [key for key, future in slot._approval_futures.items() if not future.done()]
    matched = {request_id for _message, _meta, request_id, _mid in permission_rows}
    unmatched = [key for key in live if key not in matched]
    asks.extend(
        Ask((KIND_APPROVAL,), (_approval_id(key, redact),), fallback_ts, "", None)
        for key in unmatched[: max(len(live) - len(asks), 0)]
    )
    for record in coordinator_pending:
        asks.append(
            Ask(
                (KIND_APPROVAL,),
                (_approval_id(record.get("id"), redact),),
                _or(_record_epoch(record.get("ts")), fallback_ts),
                clean_words(
                    _tool_words(record.get("tool"), record.get("tool_purpose"), redact), redact
                ),
                None,
            )
        )
    return asks


def question_asks(slot: Any, *, fallback_ts: float, redact: Callable[[str], str]) -> list[Ask]:
    """One ask per open question card of *slot*, worded by its first question.

    Any truthy record set counts, as ``needs_input`` counts it; one that is not a
    mapping of records is one card with no words and no card id. A card's id is
    its key there, made by the gateway (``card-`` and hex digits).
    """
    pending = getattr(slot, "_question_pending", None)
    if not pending:
        return []
    asks: list[Ask] = []
    for card_id, record in pending.items() if isinstance(pending, dict) else (("", None),):
        questions = record.get("questions") if isinstance(record, dict) else None
        first = questions[0] if isinstance(questions, list) and questions else {}
        text = (
            (first.get("question") or first.get("header") or "") if isinstance(first, dict) else ""
        )
        ts = _record_epoch(record.get("ts")) if isinstance(record, dict) else None
        asks.append(
            Ask(
                (KIND_QUESTION,),
                (f"question:{card_id}",),
                _or(ts, fallback_ts),
                clean_words(str(text), redact),
                None,
            )
        )
    return asks


def reply_asks(
    rows: Sequence[Mapping[str, Any]],
    reply: ReplyAsk | None,
    *,
    open_now: bool,
    is_system_notice: Callable[[str, dict], bool],
) -> list[Ask]:
    """The newest reply's asks, while still open and only when a person is the one it asks.

    *rows* are the ones the summary that found *reply* read. Who started the
    turn is read only for an open ask, outside the memoized summary, so a turn
    with a long row before its reply does not push the summary past its bound.
    """
    if reply is None or not open_now:
        return []
    # With the switch off the reply's labels count nowhere, and its options line
    # is an ask of its own, as in a reply with no label.
    labels = reply.labels if counts_labelled() else ()
    if not labels and not reply.options:
        return []
    ts = ask_epoch(reply.ts)
    if ts is None or not started_by_person(rows, reply, is_system_notice):
        return []
    kinds = tuple(
        kind
        for kind, present in ((KIND_OPTIONS, reply.options), (KIND_LABELLED, bool(labels)))
        if present
    )
    # Each label is one ask; an options line is one when no label is there to answer.
    ids = tuple(label_ask_id(label) for label in labels) or (OPTIONS_ASK_ID,)
    # shortcut: the summary keeps one line of words, its first label's, so an
    # options ask whose labels do not count is shown by that line; keep the
    # options line's own words in ``ReplyAsk`` if that line ever matters.
    return [Ask(kinds, ids, ts, reply.words, reply.row_id)]


#: A chat whose newest finished reply has waited this long while the store is not
#: alive for it (:func:`store_alive`) is read by the newest-reply rule.
STORE_BEHIND_MAX_SECS = 300.0

#: How long before Crew's own stamp of the newest reply the store's last write
#: for the chat (``seen_at``) may lie and still show the store alive for it. It
#: bounds the store writing just before Crew stamps its own row of the same
#: reply (from a hook, say); a write any time after the stamp shows it alive too.
STORE_ALIVE_SLACK_SECS = 120.0

#: Chats last seen that far behind, so the log says it once per chat. Bounded.
_behind: set[str] = set()
_BEHIND_MAX = 512


class StoreView(NamedTuple):
    """One chat's labelled questions as an app's store holds them (:func:`store_view`)."""

    #: The chat's record: ``waiting_asks_store.ChatAsks``.
    chat: Any
    #: The waiting questions that light the chat, oldest first.
    lit: tuple[Any, ...]
    #: The waiting questions a "Not now" hides, oldest first.
    quieted: tuple[Any, ...]
    #: One id per lit question, in their order (:func:`store_view`).
    lit_ids: tuple[str, ...] = ()

    def asks(self, *, fallback_ts: float, redact: Callable[[str], str]) -> list[Ask]:
        """The lit questions as one ask: rows are counted, the oldest names the words and row."""
        if not self.lit:
            return []
        oldest = self.lit[0]
        return [
            Ask(
                (KIND_LABELLED,),
                self.lit_ids,
                _or(oldest.asked_at, fallback_ts),
                clean_words(store_line_words(oldest), redact),
                oldest.crew_mid,
                tuple(_or(row.asked_at, fallback_ts) for row in self.lit),
            )
        ]

    def reply(self, reply: ReplyAsk | None) -> ReplyAsk | None:
        """What is left of the newest reply's own ask beside the store's records.

        A reply the store has read asks no labelled question of its own: its
        labels are the store's to count. A reply the store has not read yet
        keeps the labels the store holds no record of, so a label is neither
        counted twice nor lit again after it was answered. The options line
        counts as before, unless one of the reply's labels still waits in the
        store (the choices answer that question).
        """
        if reply is None:
            return None
        chat = self.chat
        asked = ask_epoch(reply.ts)
        # An unreadable stamp on either side reads as "not read yet".
        behind = asked is None or chat.through_at is None or asked > chat.through_at
        labels = (
            tuple(
                label
                for label in reply.labels
                if label not in chat.waiting_labels and label not in chat.closed_labels
            )
            if behind
            else ()
        )
        options = reply.options and not any(label in chat.waiting_labels for label in reply.labels)
        if not labels and not options:
            return None
        if labels == reply.labels and options == reply.options:
            return reply
        # shortcut: the summary keeps only the first label's line, so a reply
        # whose first label was dropped has no words; keep per-label words in
        # ``ReplyAsk`` if that line ever matters.
        first_kept = bool(reply.labels) and bool(labels) and labels[0] == reply.labels[0]
        words = reply.words if first_kept or not reply.labels else ""
        return reply._replace(labels=labels, options=options, words=words)


def store_alive(chat: Any, stamp: float) -> bool:
    """Whether the store is still writing *chat*, around the reply Crew stamped *stamp*.

    *chat* is the store's record (``waiting_asks_store.ChatAsks``); *stamp* is
    Crew's own stamp of the chat's newest finished reply, in epoch seconds. The
    store is alive for the chat when it has read that far (*stamp* at or before
    ``through_at``), or when its last write for the chat (``seen_at``, the
    writer's clock on the gateway's own machine) is no more than
    :data:`STORE_ALIVE_SLACK_SECS` before *stamp*, or after it. A write is not a
    read of that reply (it can be an answer the app sent, or a read cut short),
    so this decides only whether the store's records still stand
    (:func:`store_view`), never whether the reply's own labels were read.
    """
    if chat.through_at is not None and stamp <= chat.through_at:
        return True
    return chat.seen_at is not None and chat.seen_at >= stamp - STORE_ALIVE_SLACK_SECS


def store_line_words(row: Any) -> str:
    """A store row's asking line as a reply's label line reads: the label without its brackets."""
    line = row.line.strip()
    opener = f"[{row.label}]"
    if line.startswith(opener):
        return f"{row.label} {line[len(opener) :].strip()}".rstrip()
    return line or row.label


def created_floor(created_at: Any, rows: Sequence[Mapping[str, Any]]) -> float | None:
    """The earliest instant the chat can have asked anything, ``None`` when unknown.

    A record older than the chat belongs to an earlier chat of the same name. A
    chat restored from metadata without its creation time carries the time of
    that restore, so the oldest row it holds counts too: the earlier of the two.
    """
    created = ask_epoch(created_at)
    if created is None:
        return None
    first = ask_epoch(rows[0].get("ts")) if rows else None
    return created if first is None else min(created, first)


def row_stamp(rows: Sequence[Mapping[str, Any]], row_id: str) -> float | None:
    """The stamp of the row whose ``meta.mid`` is *row_id*, within the starter look-back."""
    if not row_id:
        return None
    # circular import: the state facade imports the row summary, which imports this.
    from kiro_crew.dashboard.state import row_mid

    for index in range(len(rows) - 1, max(len(rows) - 1 - STARTER_SCAN_ROWS, -1), -1):
        if row_mid(rows[index]) == row_id:
            return ask_epoch(rows[index].get("ts"))
    return None


def newest_reply_row(rows: Sequence[Mapping[str, Any]], stamp: str) -> str | None:
    """The ``meta.mid`` of the newest reply, the assistant row stamped *stamp*."""
    if not stamp:
        return None
    from kiro_crew.dashboard.state import row_mid

    for index in range(len(rows) - 1, max(len(rows) - 1 - STARTER_SCAN_ROWS, -1), -1):
        row = rows[index]
        if row.get("role") == "assistant" and row.get("ts") == stamp:
            return row_mid(row)
    return None


def _conducts(slot: Any) -> bool:
    # Loaded here as late as ``settle_crew_rows`` loads it.
    from kiro_crew import crew_mode

    return crew_mode.runs_crew_mode(
        getattr(slot, "agent", ""),
        getattr(slot, "agent_kind", ""),
        getattr(slot, "mode", ""),
        getattr(slot, "crew_mode_agent", "") or "",
    )


def store_view(
    chat: Any,
    slot: Any,
    rows: Sequence[Mapping[str, Any]],
    *,
    key: str,
    newest_reply_ts: str,
    turn_running: bool,
    set_aside_row: str,
    now: float,
) -> StoreView | None:
    """The store's questions for *slot*'s chat, ``None`` when the newest-reply rule applies.

    *chat* is the store's record under the chat's exact session key (*key*), or
    ``None``. When the chat's newest finished reply has waited more than
    :data:`STORE_BEHIND_MAX_SECS` while the store is not alive for the chat
    (:func:`store_alive` says no, and its stamp is that long before *now*), the
    record reads as no record, so a store that stopped being written cannot keep
    an answered question lit.

    A waiting question counts unless it is addressed to the chat's dispatching
    session (it still counts in a chat that runs Conductor mode: a worker's row
    is settled later, ``settle_crew_rows``), it has expired, or it is older than
    the chat (:func:`created_floor`). A counting question is quiet, not lit,
    when it was asked at or before the app's "Not now" mark, or at or before the
    reply the chat's own mark names (*set_aside_row*).

    A lit question's id is numbered among the counting questions of its label,
    quiet ones included, so setting one aside or bringing it back moves no id.

    With the labelled-question switch off (:func:`counts_labelled`) the store's
    questions count nowhere: ``None``, so the reply's options line counts as in
    a chat no store knows, and :func:`reply_asks` drops the reply's labels.
    """
    if chat is None or not counts_labelled():
        return None
    newest = ask_epoch(newest_reply_ts)
    # Unread AND old by the clock: the gap between two replies says nothing about
    # the store, which reads each reply a moment after it lands.
    if (
        not turn_running
        and newest is not None
        and not store_alive(chat, newest)
        and now - newest > STORE_BEHIND_MAX_SECS
    ):
        if key not in _behind and len(_behind) < _BEHIND_MAX:
            _behind.add(key)
            logger.warning(
                "waiting asks: the store is far behind a chat's newest reply, "
                "newest-reply rule in force for that chat"
            )
        return None
    _behind.discard(key)
    if not chat.waiting:
        return StoreView(chat, (), ())
    floor = created_floor(getattr(slot, "created_at", None), rows)
    hidden = chat.quiet_at
    mark = row_stamp(rows, set_aside_row)
    if mark is not None and (hidden is None or mark > hidden):
        hidden = mark
    conducts: bool | None = None
    lit: list[Any] = []
    lit_ids: list[str] = []
    quieted: list[Any] = []
    # How many counting questions of each label were met so far.
    met: dict[str, int] = {}
    for row in chat.waiting:
        if row.to_dispatcher:
            if conducts is None:
                conducts = _conducts(slot)
            if not conducts:
                continue
        if row.expires_at is not None and row.expires_at <= now:
            continue
        asked = row.asked_at
        if asked is not None and floor is not None and asked < floor:
            continue
        met[row.label] = nth = met.get(row.label, 0) + 1
        if asked is not None and hidden is not None and asked <= hidden:
            quieted.append(row)
        else:
            lit.append(row)
            lit_ids.append(label_ask_id(row.label, nth))
    return StoreView(chat, tuple(lit), tuple(quieted), tuple(lit_ids))


def needs_you_of(asks: Sequence[Ask]) -> dict[str, Any] | None:
    """The row's ``needs_you`` value for *asks*; ``None`` when there are none.

    The oldest ask names the words and row; of asks that began at the same
    instant, the first listed does.
    """
    if not asks:
        return None
    oldest = min(asks, key=lambda ask: ask.ts)
    # Sorted: when the store catches up with a reply, its asks move from the
    # reply's ask to the store's without changing which asks wait.
    ask_ids = sorted(ask_id for ask in asks for ask_id in ask.ids)
    return {
        # The count is the number of ids: the two cannot disagree.
        "count": len(ask_ids),
        "oldest_ts": oldest.ts,
        "first_words": oldest.words,
        "row_id": oldest.row_id,
        "kinds": [kind for kind in KINDS if any(kind in ask.kinds for ask in asks)],
        "ask_ids": ask_ids,
    }


#: The row field beside :data:`FIELD` that :func:`person_facts` fills.
PERSON_FIELD = "needs_you_person"
#: The slot attribute holding what the person was already told of
#: (``dashboard/needs_you_notes.py``), and its key on the metadata line.
TOLD_ATTR = "_needs_you_told"
TOLD_META_KEY = "needs_you_told"


def note_is_up(slot: Any) -> bool:
    """Whether the chat's told record says its waiting note is up."""
    told = getattr(slot, TOLD_ATTR, None)
    return isinstance(told, dict) and told.get("note") is True


def person_facts(
    asks: Sequence[Ask],
    rows: Sequence[Mapping[str, Any]],
    store: StoreView | None = None,
    told: Any = None,
) -> dict[str, Any]:
    """When the person last wrote in the chat, and which of *asks* were waiting by then.

    ``{person_ts, standing_ids}``: the stamp of the newest row a person sent,
    within :data:`STARTER_SCAN_ROWS` rows of the end (``0.0`` when there is
    none), and the sorted ids of the asks that began at or before it. An ask
    that is not standing began after the person's newest message. The note
    producer (``dashboard/needs_you_notes.py``) reads the two to tell a new
    ask under an id used before from the ask it already told the person of.

    With an app's *store* two more keys, each only when it holds something:
    ``store_replies`` maps each lit store ask's id to the stamp of the agent's
    reply its ``crew_mid`` names among those rows (``0.0`` when it names none),
    and ``store_answered`` lists the ids of the chat's *told* record whose
    label the store's newest record marks answered.
    """
    # Imported here for the reason ``started_by_person`` gives.
    from kiro_crew.memory_origin_gate import TURN_HUMAN, classify_turn

    person_ts = 0.0
    for index in range(len(rows) - 1, max(len(rows) - 1 - STARTER_SCAN_ROWS, -1), -1):
        if classify_turn(rows[index]) == TURN_HUMAN:
            person_ts = _or(ask_epoch(rows[index].get("ts")), 0.0)
            break
    standing = sorted(
        ask_id
        for ask in asks
        for ask_id, began in zip(ask.ids, ask.since or (ask.ts,) * len(ask.ids))
        if began <= person_ts
    )
    facts: dict[str, Any] = {"person_ts": person_ts, "standing_ids": standing}
    if store is None:
        return facts
    if store.lit:
        from kiro_crew.dashboard.state import row_mid

        replies = {
            row_mid(row): ask_epoch(row.get("ts"))
            for row in rows[-STARTER_SCAN_ROWS:]
            if row.get("role") == "assistant" and row_mid(row)
        }
        facts["store_replies"] = {
            ask_id: _or(replies.get(lit.crew_mid), 0.0)
            for ask_id, lit in zip(store.lit_ids, store.lit)
        }
    told_ids = told.get("ids") if isinstance(told, dict) else None
    answered = sorted(
        ask_id
        for ask_id in (told_ids if isinstance(told_ids, dict) else ())
        if ask_id.removeprefix("label:") in store.chat.answered_labels
    )
    if answered:
        facts["store_answered"] = answered
    return facts


def _asks_of_value(value: Any) -> list[Ask]:
    """A ``needs_you`` value back as one ask, so more asks can be added to it."""
    if not isinstance(value, dict):
        return []
    return [
        Ask(
            tuple(value["kinds"]),
            tuple(str(ask_id) for ask_id in value["ask_ids"]),
            float(value["oldest_ts"]),
            str(value["first_words"]),
            value["row_id"],
        )
    ]


def settle_crew_rows(state: Any, rows: list[dict[str, Any]]) -> None:
    """Apply the Crew Mode half of the rule to a whole stamped list, in place.

    Runs after ``crew_mode.stamp_rows``. A worker's row (``crew_root``) keeps
    only its approvals and question cards; while its conductor is a row of the
    list, its approvals move onto the conductor's row, the one card they can be
    decided on. A fault costs this step only: every row keeps its own value.
    """
    try:
        _settle_crew_rows(state, rows)
    except Exception:
        logger.warning("needs_you not settled for Crew Mode workers", exc_info=True)


def _settle_crew_rows(state: Any, rows: list[dict[str, Any]]) -> None:
    # circular imports: the state facade and slot_projection import this module,
    # and crew_mode is loaded here as late as slots_frame loads it.
    from kiro_crew import crew_mode
    from kiro_crew.dashboard.needs_you_aside import FIELD as REPLY_ASK_FIELD
    from kiro_crew.dashboard.slot_projection import summary_rows
    from kiro_crew.dashboard.state import _redact, parse_cls_meta

    roots = {row.get("key"): row for row in rows if row.get(crew_mode.ROOT_FIELD) is True}
    slots = getattr(state, "_slots", None) or {}
    for row in rows:
        root = row.get(crew_mode.WORKER_FIELD)
        if not root or row.get(FIELD) is None:
            continue
        slot = slots.get(row.get("key"))
        if slot is None:
            continue
        fallback = _or(ask_epoch(row.get("last_activity_ts")), 0.0)
        coordinator = getattr(slot, "_coordinator_approvals", None)
        approvals = approval_asks(
            slot,
            pending_permission_rows(slot, summary_rows(slot), parse_cls_meta),
            coordinator(slot.key) if coordinator is not None else (),
            fallback_ts=fallback,
            redact=_redact,
        )
        target = roots.get(root)
        if target is not None and target is not row and approvals:
            # The permission row is the worker's, not in the conductor's transcript.
            moved = [ask._replace(row_id=None) for ask in approvals]
            target[FIELD] = needs_you_of([*_asks_of_value(target.get(FIELD)), *moved])
            approvals = []
        row[FIELD] = needs_you_of(
            [*approvals, *question_asks(slot, fallback_ts=fallback, redact=_redact)]
        )
        # Nor can a worker's reply ask be set aside: it never asked the person.
        row[REPLY_ASK_FIELD] = None


def _record_epoch(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def _or(value: float | None, fallback: float) -> float:
    return fallback if value is None else value
