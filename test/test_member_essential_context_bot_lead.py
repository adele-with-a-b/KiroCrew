"""A Bot's lead in a git worktree reads the Bot's ``SOUL.md`` and guide from the Bot's folder.

A Bot's own chat hands its work to a lead: ``session_create`` opens the Bot's worker
and marks it thread-born from the caller's key (``members.note_worker_lineage``), and
turn admission moves it into the Bot's worktree of the repository its task names
(``crewmate_worktree_scope``). The member snapshot reads ``SOUL.md`` and the
``.kiro/steering`` tree from the Bot's folder for the Bot's own chat and for such a
lead while they run in one of the Bot's worktrees; ``AGENTS.md`` stays the
worktree's, and the size fit leaves it out whole, named in the notice, when it does
not fit beside the Bot's ``SOUL.md``. A worker the lead opens carries no mark and
keeps the worktree's block, and a chat outside the Bot's worktrees keeps its own.
"""

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import member_essential_context_helpers
import pytest

from kiro_crew import crewmate_worktree, members
from kiro_crew.config.loader import KiroCrewConfig, workspace_dir_for
from kiro_crew.member_essential_context import ESSENTIAL_OMISSION_SOURCE

# The shared fixtures, bound here by name so pytest registers them for this module.
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders
env = member_essential_context_helpers.env

#: The sizes of the case this pins: the Bot's SOUL.md, its guide and the repository's
#: AGENTS.md. SOUL.md and AGENTS.md together are close to the whole 65,000 envelope.
SOUL_CHARS, TOOLS_CHARS, AGENTS_CHARS = 32_033, 8_701, 32_107

#: The Bot's own chat, a lead it opened, and a worker that lead opened.
THREAD = "member-writer"
LEAD = "chat-7-1785396512"
WORKER = "chat-8-1785396600"


def _body(first_line: str, size: int) -> str:
    """*first_line*, then filler, exactly *size* characters long."""
    return (first_line + "\n" + "Keep this rule.\n" * (size // 16 + 1))[:size]


@pytest.fixture
def bot(env):
    """``writer``'s folder with its SOUL.md and guide, one of its worktrees, and its chats.

    The worktree sits where ``crewmate_worktree.path_for`` puts it, under the Bot's
    folder, and holds the repository's AGENTS.md and no SOUL.md. The writer template
    is a global one, so every project finds it.
    """
    record = KiroCrewConfig.load().agents["writer"]
    folder = workspace_dir_for(record.workspace).resolve()
    (folder / ".kiro" / "steering").mkdir(parents=True, exist_ok=True)
    (folder / "SOUL.md").write_text(
        _body("BOT SOUL: answer as the writer.", SOUL_CHARS), encoding="utf-8"
    )
    (folder / ".kiro" / "steering" / "TOOLS.md").write_text(
        _body("BOT GUIDE: use the draft tool.", TOOLS_CHARS), encoding="utf-8"
    )
    repo = env.project.parent / "repo"
    worktree = Path(
        crewmate_worktree.path_for(str(folder), members.member_slug("writer"), str(repo))
    )
    worktree.mkdir(parents=True)
    (worktree / "AGENTS.md").write_text(
        _body("REPO RULES: run the checks.", AGENTS_CHARS), encoding="utf-8"
    )
    agents = env.project.parent / "host-home" / ".kiro" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "writer-template.json").write_text(
        json.dumps({"name": "writer-template", "prompt": "Bound Soul: preserve the user's voice."}),
        encoding="utf-8",
    )
    members.note_crewmate_worker_session(LEAD, env.member)
    members.note_worker_lineage(LEAD, THREAD)  # the Bot's own chat opened it
    members.note_crewmate_worker_session(WORKER, env.member)
    members.note_worker_lineage(WORKER, LEAD)  # the lead opened it
    return SimpleNamespace(folder=folder, worktree=worktree)


def _turn(env, session_key: str | None, project: Path) -> str:
    """A warm turn's prompt for *session_key* in *project*, the member's snapshot in it."""
    message, _ = env.builder.build_message(
        "Continue",
        False,
        session_key,
        memory_store=env.store,
        member=env.member,
        project=str(project),
    )
    return message


def _sources(message: str) -> list[str]:
    return re.findall(r"\[Essential source: ([^\]\n]+)\]", message)


def test_the_bots_own_chat_outside_a_worktree_keeps_its_block(env, bot):
    own = _sources(_turn(env, THREAD, bot.folder))

    assert own == _sources(_turn(env, None, bot.folder))
    assert str(bot.folder / "SOUL.md") in own
    assert str(bot.folder / ".kiro" / "steering" / "TOOLS.md") in own
    assert ESSENTIAL_OMISSION_SOURCE not in own


def test_a_leads_worker_keeps_the_worktrees_agents_md_and_no_soul(env, bot):
    message = _turn(env, WORKER, bot.worktree)
    sources = _sources(message)

    assert sources == _sources(_turn(env, None, bot.worktree))
    assert str(bot.worktree / "AGENTS.md") in sources
    assert "REPO RULES: run the checks." in message
    assert [source for source in sources if os.path.basename(source) == "SOUL.md"] == []
    assert "BOT SOUL" not in message
    assert "BOT GUIDE" not in message


@pytest.mark.parametrize("session_key", [LEAD, THREAD], ids=["lead", "bots-own-chat"])
def test_a_lead_in_a_worktree_carries_the_bots_soul_and_guide_and_names_the_left_out_agents_md(
    env, bot, session_key
):
    message = _turn(env, session_key, bot.worktree)
    sources = _sources(message)

    assert str(bot.folder / "SOUL.md") in sources
    assert str(bot.folder / ".kiro" / "steering" / "TOOLS.md") in sources
    assert "BOT SOUL: answer as the writer." in message
    assert "BOT GUIDE: use the draft tool." in message
    # SOUL.md and the repository's AGENTS.md cannot both fit: AGENTS.md leaves whole.
    assert str(bot.worktree / "AGENTS.md") not in sources
    assert "REPO RULES" not in message
    assert ESSENTIAL_OMISSION_SOURCE in sources
    assert f"{bot.worktree / 'AGENTS.md'} ({AGENTS_CHARS:,} characters)" in message


@pytest.mark.parametrize("where", ["bot-folder", "other-project"])
def test_a_lead_outside_a_worktree_keeps_its_block(env, bot, where):
    project = bot.folder if where == "bot-folder" else env.project
    sources = _sources(_turn(env, LEAD, project))

    assert sources == _sources(_turn(env, None, project))
    soul = [source for source in sources if os.path.basename(source) == "SOUL.md"]
    assert soul == [str(Path(os.path.realpath(project)) / "SOUL.md")]
