"""The attachment lists a send's ``meta`` may carry, normalized and bounded.

Moved whole out of ``chat_delivery.py`` to keep that file under the 2,000-line
cap; ``chat_delivery`` still exports ``attachment_meta`` and owns the bounds.
"""

from __future__ import annotations

import logging

from kiro_crew.dashboard.chat_utils import _redact_meta
from kiro_crew.dashboard.slot_queue_repository import ATTACHMENT_META_KEYS

# ``chat_delivery``'s logger name, so the refusal lines read as they did.
logger = logging.getLogger("kiro_crew.dashboard.chat_delivery")


def attachment_meta(user_meta: dict | None) -> dict[str, list[str]]:
    """The attachment lists of a send's ``meta``, reduced to lists of strings.

    Anything that is not a non-empty list of non-empty strings is dropped
    rather than carried: these lists are indexed by marker number on the
    render side, so a malformed entry would shift every later marker onto the
    wrong path. An empty result means "carry nothing", keeping the entry meta
    in its prior shape for a send without attachments. An entry that does
    carry them drains alone (``chat_utils.carries_attachments``), so the row
    the drain writes has exactly one text for the lists to index.

    The paths pass through ``_redact_meta``, the same redaction every persisted
    row meta gets: a path is user-supplied text and can embed a credential
    just as a message can, and this list reaches every client of the slot
    (queue entry, drained row, ``queue_pop`` frame) -- the same places the
    message text reaches only after ``redact_credentials``.

    Bounded here, at the point of retention: a list over
    ``ATTACHMENT_LIST_MAX_ITEMS`` entries, or one carrying a path over
    ``ATTACHMENT_PATH_MAX_LEN`` chars, is refused WHOLE rather than sliced. A
    list cut at N leaves the markers past N resolving through the renderer's
    whitespace-bounded fallback (a spaced path truncated at its first space),
    and a path cut in place is a different path -- so the refusal takes the
    same shape a malformed list already gets, and says so once in the log.
    """
    # Read at call time: ``chat_delivery`` owns the bounds and imports this module.
    from kiro_crew.dashboard.chat_delivery import (
        ATTACHMENT_LIST_MAX_ITEMS,
        ATTACHMENT_PATH_MAX_LEN,
    )

    out: dict[str, list[str]] = {}
    if not isinstance(user_meta, dict):
        return out
    for key in ATTACHMENT_META_KEYS:
        raw = user_meta.get(key)
        if not isinstance(raw, list) or not raw:
            continue
        if not all(isinstance(p, str) and p for p in raw):
            continue
        if len(raw) > ATTACHMENT_LIST_MAX_ITEMS:
            logger.warning(
                "attachment meta %r refused: %d entries over the %d-entry bound",
                key,
                len(raw),
                ATTACHMENT_LIST_MAX_ITEMS,
            )
            continue
        longest = max(len(p) for p in raw)
        if longest > ATTACHMENT_PATH_MAX_LEN:
            logger.warning(
                "attachment meta %r refused: a %d-char path over the %d-char bound",
                key,
                longest,
                ATTACHMENT_PATH_MAX_LEN,
            )
            continue
        out[key] = list(raw)
    if not out:
        return out
    redacted = _redact_meta(out)
    return {k: v for k, v in redacted.items() if isinstance(v, list)}
