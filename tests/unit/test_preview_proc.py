"""Preview process probes, group signalling, and start-time identity."""

from __future__ import annotations

import os
import signal

from switchbay import preview_proc as proc


def test_get_process_start_time_for_self_and_missing():
    mine = proc.get_process_start_time(os.getpid())
    assert mine
    assert proc.get_process_start_time(os.getpid()) == mine
    assert proc.get_process_start_time(2_000_000_000) is None


def test_signal_posix_group_does_not_fall_back_to_os_kill(monkeypatch):
    if os.name == "nt":
        return
    killed: list[tuple[str, int]] = []

    def fake_killpg(pgid, sig):
        raise ProcessLookupError

    def fake_kill(pid, sig):
        killed.append(("kill", pid))

    monkeypatch.setattr(proc.os, "killpg", fake_killpg)
    monkeypatch.setattr(proc.os, "kill", fake_kill)
    proc.signal_posix_group(4242, signal.SIGTERM)
    assert killed == []


def test_record_matches_dead_leader_with_live_group(monkeypatch):
    if os.name == "nt":
        return
    monkeypatch.setattr(proc, "pid_alive", lambda pid: False)
    monkeypatch.setattr(proc, "posix_group_alive", lambda pgid: pgid == 99)
    assert proc.record_matches_live_tree(pid=99, pgid=99, start_time="linux:1")
    monkeypatch.setattr(proc, "posix_group_alive", lambda pgid: False)
    assert not proc.record_matches_live_tree(pid=99, pgid=99, start_time="linux:1")
