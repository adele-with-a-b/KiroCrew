"""The process's one boot pacer, which every start of a restore waits on.

The pacing itself is :class:`~kiro_crew.autonudge_service.boot_pacer.BootPacer`;
this module only holds the one instance a process shares, so the four kinds of
start a gateway start causes take turns in ONE queue: the loops due at boot
(``AutoNudgeService.start``), a peer's message to a cold chat
(``dashboard.boot_hold``), the boot's resume of the chats a stop cut
(``dashboard.restart_resume``) and each memory consolidation pass
(``history_consolidation_pass``). A message a person typed never waits here.

The gateway opens the restore (:func:`open_restore`) before the dashboard serves,
so a peer's message sent before the loop service starts is held too, even on a boot
with nothing to restore; the loop service's start then queues the loops due at boot
and says so (``boot_queued``), which lets the restore end once they are gone.
``AutoNudgeService.stop`` releases the instance, so a later start in the same
process (a test's second service) is a new restore with a pacer of its own.
"""

from __future__ import annotations

from kiro_crew.autonudge_service.boot_pacer import BootPacer

_PACER: "BootPacer | None" = None


def pacer() -> BootPacer:
    """The process's pacer, built on first use."""
    global _PACER
    if _PACER is None:
        _PACER = BootPacer()
    return _PACER


def open_restore() -> None:
    """Open the process's restore; the gateway calls it before the dashboard serves."""
    pacer().open_restore()


def restoring_pacer() -> BootPacer | None:
    """The process's pacer while its restore is open, else ``None``. Builds nothing."""
    current = _PACER
    return current if current is not None and current.restoring() else None


def release_pacer(current: BootPacer | None = None) -> None:
    """Let the process's pacer go (only when it is *current*, if given)."""
    global _PACER
    if current is None or _PACER is current:
        _PACER = None


async def take_turn_while_restoring(entry_id: str, *, first: bool = False) -> bool:
    """Wait *entry_id*'s turn when the restore is open; True when it waited a turn."""
    current = restoring_pacer()
    if current is None:
        return False
    await current.take_turn(entry_id, first=first)
    return True
