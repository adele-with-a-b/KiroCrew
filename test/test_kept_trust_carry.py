"""A chat's own Trust or Read is carried once from the store an earlier build wrote.

The earlier build kept approval modes in ``<data home>/kept-trust/``, unsigned. This
build's first start on such a data home carries the person's own picks into its
signed store and tells them about everything it does not carry (``kept_trust_carry``).

A start here is a dashboard state restored through the gateway's restore seam over a
data home that holds the old directory, as the swap of the build leaves it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from chat_test_helpers import _make_state
from test_chat_trust_restart_notice import (
    KEY,
    _boot,
    _notes_for,
    _rows_about_mode,
    _settle,
    _turned_off_rows,
)

from conftest import requires_symlinks
from kiro_crew import kept_grants, kept_trust_carry
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import token_secret
from kiro_crew.dashboard.chat_utils import _history_key_for, slot_history_key
from kiro_crew.kept_trust_carry import Carry, OldEntry
from kiro_crew.safety_override import safety_override

OTHER = "chat-2-reports"
#: A wall-clock deadline far past any run of this file.
_LATER = 4102444800.0


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home holding one open chat with a transcript, and its own signing key."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    seed = _make_state(tmp_path / "sessions")
    seed.conversation_log.append(_history_key_for(KEY), "user", "Check the nightly job.")
    seed.conversation_log.append(_history_key_for(KEY), "assistant", "On it.")
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [KEY], "ts": 0.0}), encoding="utf-8"
    )
    return tmp_path


def _old_dir(home: Path) -> Path:
    return home / kept_trust_carry.OLD_LEAF


def _entry(key: str, mode: str = "trust", *, card: bool = False, inherited: bool = False) -> dict:
    return {"key": key, "mode": mode, "card_scoped": card, "inherited": inherited}


def _plant(home: Path, *chats: dict, version: int = 2) -> Path:
    """The old build's chats record, as its last save left it."""
    directory = _old_dir(home)
    directory.mkdir(mode=0o700, exist_ok=True)
    record = directory / "chats.json"
    record.write_text(json.dumps({"version": version, "chats": list(chats)}), encoding="utf-8")
    record.chmod(0o600)
    return record


def _open_second_chat(home: Path) -> None:
    seed = _make_state(home / "sessions")
    seed.conversation_log.append(_history_key_for(OTHER), "user", "Weekly report.")
    seed.conversation_log.append(_history_key_for(OTHER), "assistant", "Done.")
    (home / "open_slots.json").write_text(
        json.dumps({"keys": [KEY, OTHER], "ts": 0.0}), encoding="utf-8"
    )


async def _start(home: Path):
    """A new process image's start on *home*."""
    kept_trust_carry._reset_for_tests()
    return await _boot(home)


def _audits(audit) -> list[dict]:
    return [c.kwargs for c in audit.return_value.log_api_access.call_args_list]


def _carry_audits(audit, operation: str) -> list[dict]:
    return [a for a in _audits(audit) if a.get("operation") == f"kept_trust_carry:{operation}"]


def _failure_notes(state) -> list[dict]:
    return [n for n in state._notification_log if n.get("title") == kept_trust_carry.FAILED_TITLE]


class TestTheOwnersOwnPickComesBack:
    @pytest.mark.asyncio
    async def test_own_trust_and_read_come_back_through_the_new_store(self, home: Path) -> None:
        _open_second_chat(home)
        _plant(home, _entry(KEY, "trust"), _entry(OTHER, "trust_reads"))

        with patch("kiro_crew.sel.sel") as audit:
            state = await _start(home)
        try:
            trusted, reading = state.get_slot(KEY), state.get_slot(OTHER)
            assert trusted._trust is True
            assert reading._trust_reads is True and reading._trust is False
            state.sessions.set_approval_policy.assert_any_call(slot_history_key(trusted), "auto")
            enabled = {
                (a["operation"], a["resources"])
                for a in _audits(audit)
                if a.get("caller") == "dashboard:kept_after_restart" and a["outcome"] == "enabled"
            }
            assert enabled == {
                ("mode_change:trust", f"{KEY}, kept_after_restart"),
                ("mode_change:trust_reads", f"{OTHER}, kept_after_restart"),
            }
            [note] = _notes_for(state)
            assert note["title"] == "Trust mode was kept after a restart"
            [line] = _carry_audits(audit, "imported")
            assert line["caller"] == "gateway:kept_trust_carry"
            assert line["resources"] == "carried:2, notice_only:0, skipped:0"
            # Retired: the old directory is gone from both places, the mark stays.
            assert not _old_dir(home).exists()
            store = home / kept_grants.KEPT_GRANTS_LEAF
            assert not (store / kept_trust_carry.CARRY_LEAF).exists()
            assert not (store / kept_trust_carry.READ_LEAF).exists()
            assert (store / kept_trust_carry.MARK_FILE).is_file()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_carried_chat_is_in_the_signed_record_and_a_restart_keeps_it(
        self, home: Path
    ) -> None:
        _plant(home, _entry(KEY, "trust"))
        first = await _start(home)
        try:
            assert first.get_slot(KEY)._trust is True
            chat_persistence.save_all_slots_to_history(first)
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")
            assert body is not None
            [chat] = body["chats"]
            assert (chat["key"], chat["mode"], chat["keep"]) == (KEY, "trust", True)
        finally:
            await _settle(first)

        second = await _start(home)
        try:
            assert second.get_slot(KEY)._trust is True
        finally:
            await _settle(second)


class TestNothingWiderComesBack:
    @pytest.mark.asyncio
    async def test_a_cards_crew_member_trust_is_not_restored_and_gets_the_button(
        self, home: Path
    ) -> None:
        _plant(home, _entry(KEY, "trust", card=True))
        state = await _start(home)
        try:
            slot = state.get_slot(KEY)
            assert slot._trust is False and slot._trust_card_scoped is False
            [row] = _turned_off_rows(state)
            assert row["meta"]["approval_mode"] == "trust"
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_an_inherited_posture_is_not_made_an_own_pick(self, home: Path) -> None:
        _plant(home, _entry(KEY, "trust", inherited=True))
        with patch("kiro_crew.sel.sel") as audit:
            state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert not [a for a in _audits(audit) if a.get("outcome") == "enabled"]
            [line] = _carry_audits(audit, "imported")
            assert "notice_only:card_or_inherited:1" in line["resources"]
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_chat_that_was_not_reopened_gets_nothing(self, home: Path) -> None:
        _plant(home, _entry("chat-9-closed", "trust"))
        with patch("kiro_crew.sel.sel") as audit:
            state = await _start(home)
        assert state.get_slot("chat-9-closed") is None
        assert state.get_slot(KEY)._trust is False
        assert state._notification_log == []
        [line] = _carry_audits(audit, "imported")
        assert line["resources"].startswith("carried:0, notice_only:0, skipped:1")

    @pytest.mark.asyncio
    async def test_an_apps_chat_gets_nothing(self, home: Path) -> None:
        state = await _start(home)
        state.get_slot(KEY)._app = "reports-app"
        carry = Carry(entries=(OldEntry(KEY, "trust", True),))
        assert await kept_trust_carry.resolve(state, (), carry) == ()

    @pytest.mark.asyncio
    async def test_a_chat_sharing_its_session_gets_the_notice_only(self, home: Path) -> None:
        _open_second_chat(home)
        state = await _start(home)
        shared = slot_history_key(state.get_slot(KEY))
        with patch("kiro_crew.dashboard.chat_trust_restart._session_of", return_value=shared):
            carry = Carry(entries=(OldEntry(KEY, "trust", True),))
            [entry] = await kept_trust_carry.resolve(state, (), carry)
        assert (entry.key, entry.keep) == (KEY, False)

    @pytest.mark.asyncio
    async def test_a_worker_the_old_record_did_not_show_is_not_raised(self, home: Path) -> None:
        _open_second_chat(home)
        state = await _start(home)
        worker = state.get_slot(OTHER)
        worker._created_by = KEY
        worker._posture_inherited = True
        carry = Carry(entries=(OldEntry(KEY, "trust", True),))
        [entry] = await kept_trust_carry.resolve(state, (), carry)
        assert entry.keep is False


class TestAStopThePersonChoseEndsThem:
    @pytest.mark.parametrize("stop", ["old_mark", "new_mark"])
    @pytest.mark.asyncio
    async def test_either_stop_mark_restores_nothing_and_owes_no_notice(
        self, home: Path, stop: str
    ) -> None:
        _plant(home, _entry(KEY, "trust"))
        if stop == "old_mark":
            (_old_dir(home) / "owner-stop").write_text("cli", encoding="utf-8")
        else:
            assert kept_grants.mark_user_stop("cli")

        state = await _start(home)
        assert state.get_slot(KEY)._trust is False
        assert state._notification_log == []
        assert _rows_about_mode(state) == []
        assert not _old_dir(home).exists()
        assert not (home / kept_grants.KEPT_GRANTS_LEAF / kept_trust_carry.CARRY_LEAF).exists()


class TestThePolicyStillDecides:
    @pytest.mark.asyncio
    async def test_a_policy_that_denies_trust_restores_nothing_and_says_so(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _plant(home, _entry(KEY, "trust"))
        monkeypatch.setattr(
            "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: mode == "normal"
        )
        with patch("kiro_crew.sel.sel") as audit:
            state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            denied = [a for a in _audits(audit) if a.get("operation") == "mode_change:trust"]
            assert [(a["outcome"], a["resources"]) for a in denied] == [
                ("denied", f"{KEY}, reason:policy")
            ]
            [note] = _notes_for(state)
            assert note["title"] == "Trust mode was turned off by a restart"
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_ceiling_still_installing_gives_the_notice_never_a_grant(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = await _start(home)
        monkeypatch.setattr("kiro_crew.approval_mode_policy.ensure_resolved", lambda: None)
        monkeypatch.setattr("kiro_crew.approval_mode_policy.verdict_pending", lambda: True)
        carry = Carry(entries=(OldEntry(KEY, "trust", True),))
        [entry] = await kept_trust_carry.resolve(state, (), carry)
        assert entry.keep is False


class TestOneShot:
    @pytest.mark.asyncio
    async def test_a_second_start_removes_a_planted_old_record_unread(self, home: Path) -> None:
        first = await _start(home)
        assert first.get_slot(KEY)._trust is False
        _plant(home, _entry(KEY, "trust"))

        with patch("kiro_crew.sel.sel") as audit:
            second = await _start(home)
        try:
            assert second.get_slot(KEY)._trust is False
            # Never silence: it may be what a start that died, or a step back to the
            # earlier build, left of the person's own picks.
            assert len(_failure_notes(second)) == 1
            assert not _old_dir(home).exists()
            [line] = _carry_audits(audit, "removed_unread")
            assert (line["outcome"], line["resources"]) == ("disabled", "reason:already_started")
            # Said once: nothing is owed to the start after it.
            assert not (home / kept_grants.KEPT_GRANTS_LEAF / kept_trust_carry.NOTE_FILE).exists()
        finally:
            await _settle(second)

    @pytest.mark.asyncio
    async def test_a_mark_that_cannot_be_written_restores_nothing_and_says_so(
        self, home: Path
    ) -> None:
        _plant(home, _entry(KEY, "trust"))
        with patch("kiro_crew.kept_trust_carry.atomic_write", side_effect=OSError("disk full")):
            state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            [note] = _failure_notes(state)
            assert note["kind"] == "safety"
            assert not _old_dir(home).exists()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_an_old_directory_a_start_began_to_read_is_removed_unread(
        self, home: Path
    ) -> None:
        # A start that died between its read and the end of the restore left it there.
        first = await _start(home)
        await _settle(first)
        _plant(home, _entry(KEY, "trust"))
        store = home / kept_grants.KEPT_GRANTS_LEAF
        os.rename(_old_dir(home), store / kept_trust_carry.READ_LEAF)

        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not (store / kept_trust_carry.READ_LEAF).exists()
        finally:
            await _settle(state)


def _start_without_the_dashboard() -> None:
    """A new process image that starts agents with no dashboard: only the gate runs."""
    kept_trust_carry._reset_for_tests()
    kept_grants._reset_for_tests()
    kept_trust_carry.gate()


def _store(home: Path) -> Path:
    return home / kept_grants.KEPT_GRANTS_LEAF


class TestTheGateRunsBeforeAnyAgent:
    """No start of this build leaves the old directory where an agent can write it."""

    @pytest.mark.asyncio
    async def test_a_record_planted_after_a_start_without_the_dashboard_is_never_read(
        self, home: Path
    ) -> None:
        _start_without_the_dashboard()
        assert (_store(home) / kept_trust_carry.MARK_FILE).is_file()
        # An agent of that start writes the old directory, as the earlier build would.
        _plant(home, _entry(KEY, "trust"))

        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not _old_dir(home).exists()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_the_persons_picks_moved_in_by_such_a_start_come_back_at_the_next_one(
        self, home: Path
    ) -> None:
        _open_second_chat(home)
        _plant(home, _entry(KEY, "trust"))
        _start_without_the_dashboard()
        assert not _old_dir(home).exists()
        assert (_store(home) / kept_trust_carry.CARRY_LEAF).is_dir()
        # An agent of that start plants a pick for another chat.
        _plant(home, _entry(OTHER, "trust"))

        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is True
            assert state.get_slot(OTHER)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not _old_dir(home).exists()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_stop_the_person_chose_between_those_starts_ends_the_moved_modes(
        self, home: Path
    ) -> None:
        _plant(home, _entry(KEY, "trust"))
        _start_without_the_dashboard()
        assert kept_grants.mark_user_stop("cli")
        # The next start has no dashboard either, and uses the stop's mark up.
        _start_without_the_dashboard()
        assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP

        state = await _start(home)
        assert state.get_slot(KEY)._trust is False
        assert state._notification_log == []
        assert not (_store(home) / kept_trust_carry.CARRY_LEAF).exists()

    @pytest.mark.asyncio
    async def test_a_start_whose_mark_failed_still_stops_the_next_start_reading(
        self, home: Path
    ) -> None:
        with patch("kiro_crew.kept_trust_carry.atomic_write", side_effect=OSError("disk full")):
            first = await _start(home)
        assert _failure_notes(first) == []
        _plant(home, _entry(KEY, "trust"))

        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not _old_dir(home).exists()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_mark_whose_sync_the_disk_refuses_carries_nothing(self, home: Path) -> None:
        def refuse(path, *, best_effort: bool = False) -> None:
            if not best_effort:
                raise OSError(5, "Input/output error")

        _plant(home, _entry(KEY, "trust"))
        with patch("kiro_crew.kept_trust_carry.fsync_dir", side_effect=refuse):
            state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not _old_dir(home).exists()
            assert not (_store(home) / kept_trust_carry.CARRY_LEAF).exists()
        finally:
            await _settle(state)

    def test_every_agent_session_spawn_passes_the_gate(self, home: Path) -> None:
        from types import SimpleNamespace

        from kiro_crew.acp import client_spawn_env

        class _Stop(Exception):
            pass

        _plant(home, _entry(KEY, "trust"))
        kept_trust_carry._reset_for_tests()
        with patch.object(client_spawn_env, "ensure_directory", side_effect=_Stop):
            with pytest.raises(_Stop):
                client_spawn_env._prepare_spawn_workspace(SimpleNamespace(_work_dir=home / "w"))
        # Marked and moved before the session's first step.
        assert (_store(home) / kept_trust_carry.MARK_FILE).is_file()
        assert not _old_dir(home).exists()

    def test_the_gateway_and_the_agent_commands_pass_the_gate_first(self) -> None:
        import inspect

        from kiro_crew import cli

        source = inspect.getsource(cli.main)
        call = "kept_trust_carry.gate()"
        # The gateway: under its single-instance lock, before its loop starts.
        locked = source.index("_gw_lock = GatewayLock(")
        started = source.index("asyncio.run(_gateway(")
        assert locked < source.index(call, locked) < started
        # chat, run, consolidate and eval: before the first agent work of the command.
        jailed = source.index("_jail_reexec_gate(args.command")
        guard = source.rindex("if args.command in _JAILED_COMMANDS:", 0, jailed)
        assert guard < source.index(call, guard) < jailed


class TestAStartThatDiesSaysSoAtTheNextOne:
    @pytest.mark.asyncio
    async def test_the_old_directory_stays_until_the_restore_has_returned(self, home: Path) -> None:
        _plant(home, _entry(KEY, "trust"))
        with patch(
            "kiro_crew.dashboard.chat_trust_restart.restore_or_report",
            side_effect=RuntimeError("the start died here"),
        ):
            try:
                await _start(home)
            except Exception:  # noqa: BLE001 - the start is meant to die
                pass
        assert (_store(home) / kept_trust_carry.READ_LEAF).is_dir()

        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not (_store(home) / kept_trust_carry.READ_LEAF).exists()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_it_stays_while_the_signed_record_does_not_hold_the_carried_chat(
        self, home: Path
    ) -> None:
        _plant(home, _entry(KEY, "trust"))
        with patch("kiro_crew.kept_grants.write_record"), patch("kiro_crew.sel.sel") as audit:
            first = await _start(home)
        try:
            assert first.get_slot(KEY)._trust is True
            assert (_store(home) / kept_trust_carry.READ_LEAF).is_dir()
            [line] = _carry_audits(audit, "not_retired")
            assert line["resources"] == "reason:record_not_written"
        finally:
            await _settle(first)

    @pytest.mark.asyncio
    async def test_a_home_with_no_picks_gets_no_note_at_its_second_start(self, home: Path) -> None:
        # The earlier build always left its directory, empty when no chat held a mode.
        _old_dir(home).mkdir(mode=0o700)
        first = await _start(home)
        assert first._notification_log == []
        assert sorted(p.name for p in _store(home).iterdir()) == [kept_trust_carry.MARK_FILE]

        second = await _start(home)
        assert second._notification_log == []


class TestADirectoryOrFileSwappedIn:
    @requires_symlinks
    @pytest.mark.asyncio
    async def test_a_link_put_in_its_place_after_the_check_is_refused(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _plant(home, _entry(KEY, "trust"))
        planted = home / "planted"
        planted.mkdir(mode=0o700)
        (planted / "chats.json").write_text(
            json.dumps({"version": 2, "chats": [_entry(KEY)]}), encoding="utf-8"
        )
        (planted / "chats.json").chmod(0o600)
        real_rename = os.rename

        def swap_then_rename(src, dst, *args, **kwargs):
            if Path(src) == _old_dir(home) and Path(dst).name == kept_trust_carry.CARRY_LEAF:
                real_rename(src, home / "aside")
                os.symlink(planted, src)
            return real_rename(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "rename", swap_then_rename)
        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not (_store(home) / kept_trust_carry.CARRY_LEAF).is_symlink()
            assert not (_store(home) / kept_trust_carry.READ_LEAF).is_symlink()
        finally:
            await _settle(state)

    @pytest.mark.skipif(not hasattr(os, "link"), reason="no hard links here")
    @pytest.mark.asyncio
    async def test_a_record_with_a_second_name_is_refused(self, home: Path) -> None:
        record = _plant(home, _entry(KEY, "trust"))
        os.link(record, home / "second-name.json")

        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
        finally:
            await _settle(state)


def _as_link(home: Path) -> None:
    target = home / "elsewhere.json"
    target.write_text(json.dumps({"version": 2, "chats": [_entry(KEY)]}), encoding="utf-8")
    target.chmod(0o600)
    directory = _old_dir(home)
    directory.mkdir(mode=0o700)
    (directory / "chats.json").symlink_to(target)


def _as_fifo(home: Path) -> None:
    directory = _old_dir(home)
    directory.mkdir(mode=0o700)
    os.mkfifo(directory / "chats.json", 0o600)


def _oversized(home: Path) -> None:
    record = _plant(home, _entry(KEY))
    record.write_text(record.read_text(encoding="utf-8") + " " * (256 * 1024), encoding="utf-8")


def _bad_json(home: Path) -> None:
    _plant(home).write_text("{not json", encoding="utf-8")


def _writable_by_others(home: Path) -> None:
    _plant(home, _entry(KEY))
    _old_dir(home).chmod(0o777)


def _file_writable_by_others(home: Path) -> None:
    _plant(home, _entry(KEY)).chmod(0o666)


class TestARecordThatIsNotTheOldBuildsOwn:
    @pytest.mark.parametrize(
        "plant",
        [
            pytest.param(_as_link, marks=requires_symlinks, id="link"),
            pytest.param(
                _as_fifo,
                marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO here"),
                id="fifo",
            ),
            pytest.param(_oversized, id="oversized"),
            pytest.param(lambda home: _plant(home, _entry(KEY), version=1), id="version_1"),
            pytest.param(_bad_json, id="bad_json"),
            pytest.param(
                _writable_by_others,
                marks=pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits"),
                id="directory_others_can_write",
            ),
            pytest.param(
                _file_writable_by_others,
                marks=pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits"),
                id="file_others_can_write",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_it_restores_nothing_and_says_so(self, home: Path, plant) -> None:
        plant(home)
        state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            assert len(_failure_notes(state)) == 1
            assert not _old_dir(home).exists()
        finally:
            await _settle(state)


class TestAnErrorRestoresNothing:
    @pytest.mark.asyncio
    async def test_an_error_while_sorting_turns_every_entry_into_a_notice(self, home: Path) -> None:
        _plant(home, _entry(KEY, "trust"))
        with patch(
            "kiro_crew.kept_trust_carry._crewmate_keys", side_effect=RuntimeError("unreadable")
        ):
            state = await _start(home)
        try:
            assert state.get_slot(KEY)._trust is False
            [row] = _turned_off_rows(state)
            assert row["meta"]["approval_mode"] == "trust"
            assert len(_failure_notes(state)) == 1
        finally:
            await _settle(state)


class TestTheOldAutoApproveGrant:
    @pytest.mark.asyncio
    async def test_an_old_grant_alone_is_retired_by_the_same_start(self, home: Path) -> None:
        directory = _old_dir(home)
        directory.mkdir(mode=0o700)
        grant = directory / "yolo.json"
        grant.write_text(
            json.dumps({"version": 1, "source": "dashboard", "permanent": True}), encoding="utf-8"
        )
        grant.chmod(0o600)

        state = await _start(home)
        assert not (home / kept_grants.KEPT_GRANTS_LEAF / kept_trust_carry.CARRY_LEAF).exists()
        assert _failure_notes(state) == []
        assert state.get_slot(KEY)._trust is False

    @pytest.mark.parametrize(
        ("record", "noted"),
        [
            ({"source": "dashboard", "expires_at": _LATER, "permanent": False}, True),
            ({"source": "dashboard", "expires_at": 0.0, "permanent": True}, True),
            ({"source": "dashboard", "expires_at": 1.0, "permanent": False}, False),
            ({"source": "config", "expires_at": _LATER, "permanent": False}, False),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_live_old_grant_gets_one_note_and_is_never_granted(
        self, home: Path, record: dict, noted: bool
    ) -> None:
        directory = _old_dir(home)
        directory.mkdir(mode=0o700)
        grant = directory / "yolo.json"
        grant.write_text(json.dumps({"version": 1, "image": "old", **record}), encoding="utf-8")
        grant.chmod(0o600)
        kept_trust_carry._reset_for_tests()
        state = _make_state(home / "sessions")

        await srv._notify_restart_dropped_grant(state)

        try:
            titles = [n["title"] for n in state._notification_log]
            assert titles == ([kept_trust_carry.YOLO_TITLE] if noted else [])
            assert safety_override().is_active() is False
            assert not _old_dir(home).exists()
        finally:
            await _settle(state)
