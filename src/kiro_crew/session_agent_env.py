"""The env var that names the agent one claude session runs.

Held outside ``constants.py``, which sits at the 2,000-line cap.
"""

from __future__ import annotations

# The agent ONE claude session runs, from Crew's own session record, set on every
# claude session's envelope for its ``claude`` child
# (``client_claude_session._name_the_session_agent``). Not the runtime's
# (``constants.KIROCREW_RUNTIME_AGENT_ENV``): a process env is fixed at spawn, and
# one inherited from a parent (a gateway started in a chat's shell) names another
# session's, so the spawn builders drop it.
# A label, not proof of who created the session: any chat able to create a session
# can create one that runs ``kirocrew-conductor``.
KIROCREW_SESSION_AGENT_ENV = "KIROCREW_SESSION_AGENT"
