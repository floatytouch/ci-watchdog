"""The macOS code path of the reaper: ps parsing and ps failure handling, run on any OS."""

import subprocess

from ci_watchdog import reaper

TOKEN = "tok-123"
DARWIN_PS = f"""\
  100   100 Ss   /bin/bash -c build
  101   100 S    /usr/bin/sleep 120
  200   200 S    /usr/bin/python3 worker.py PATH=/usr/bin CI_WATCHDOG_TOKEN={TOKEN} HOME=/Users/runner
  201   201 S    /usr/bin/python3 other.py CI_WATCHDOG_TOKEN={TOKEN}-other HOME=/Users/runner
  300   300 Z    (defunct)
  400   100 Z+   /bin/zombie
garbage line
"""


def test_parse_matches_group_and_token_escapee():
    assert reaper.parse_ps_output(DARWIN_PS, pgid=100, token=TOKEN) == {100, 101, 200}


def test_parse_ignores_zombies_and_malformed_lines():
    found = reaper.parse_ps_output(DARWIN_PS, pgid=300, token="absent")
    assert found == set()


def test_ps_command_asks_for_environment_with_a_timeout(monkeypatch):
    calls = []

    def fake_run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, stdout=DARWIN_PS, stderr="")

    monkeypatch.setattr(reaper.subprocess, "run", fake_run)
    assert reaper._ps_matches(100, TOKEN) == {100, 101, 200}
    command, options = calls[0]
    assert command[:3] == ["ps", "-E", "-ax"]
    assert options["timeout"] == reaper.PS_TIMEOUT_SECONDS


def _failing_ps(error):
    def fake_run(command, **options):
        raise error

    return fake_run


def test_ps_timeout_falls_back_to_process_group(monkeypatch, capsys):
    monkeypatch.setattr(reaper.subprocess, "run", _failing_ps(subprocess.TimeoutExpired("ps", 5)))
    monkeypatch.setattr(reaper, "_group_exists", lambda pgid: True)
    assert reaper._ps_matches(100, TOKEN) == {100}
    assert "ps failed" in capsys.readouterr().err


def test_ps_error_with_vanished_group_finds_nothing(monkeypatch):
    error = subprocess.CalledProcessError(1, "ps")
    monkeypatch.setattr(reaper.subprocess, "run", _failing_ps(error))
    monkeypatch.setattr(reaper, "_group_exists", lambda pgid: False)
    assert reaper._ps_matches(100, TOKEN) == set()


def test_list_matching_uses_ps_without_proc(monkeypatch):
    monkeypatch.setattr(reaper, "PROC_ROOT", "/nonexistent-proc")
    monkeypatch.setattr(reaper, "_ps_matches", lambda pgid, token: {100, 101, 7})
    assert reaper.list_matching_pids(100, TOKEN, {7}) == {100, 101}
