"""Whether a turn's agent session reports serving a model other than a pick.

The caller hands over the client a turn ran on and the pick to judge. This module
finds the agent session on that client's wrapper chain and compares the model the
session reports serving with every spelling a switch to the pick can record, so
the caller asks the question without knowing which provider class answers it.

The pick's translation to the backend's own id stays with the caller, who passes
it in as *wire_id_of*: the SDK does not reach back into the dashboard for it.
Importing it costs only the stdlib; the provider layer loads when it is called.
"""

from __future__ import annotations

from typing import Any, Callable

__all__ = ["reports_another_model"]


def reports_another_model(client: object, pick: str, wire_id_of: Callable[[Any, str], str]) -> bool:
    """Whether the first agent session on *client*'s wrapper chain serves a model *pick* is not.

    *wire_id_of* translates *pick* to the id this session's ``set_model`` takes,
    given the session and the pick. The served model is compared with every
    spelling a switch to that id can record (``recorded_model_spellings``). False
    when the chain holds no agent session, when the session reports no model, and
    when the pick has no id on this backend: an unknown model is not another one.
    Only the first session on the chain is read.
    """
    from kiro_crew.providers.acp import AcpProvider
    from kiro_crew.wrapper_chain import wrapper_chain

    for node in wrapper_chain(client):
        if isinstance(node, AcpProvider):
            served = node.served_model
            wire = wire_id_of(node, pick)
            return bool(served and wire) and served not in node.recorded_model_spellings(wire)
    return False
