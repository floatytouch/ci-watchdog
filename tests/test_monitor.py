import os
import signal
import subprocess
import sys
import time

import pytest

from scenarios import STALL_ARGS, assert_stall_tripped, run_stall_scenario
from support import CI_WATCH, SETSID, MARK_ENV_NAME as MARK_VAR, child_env, pid_alive, run_watch, wait_for_census, wait_for_file


def test_stall_trips_and_writes_diagnostics(mark, tmp_path):
    result = run_stall_scenario(mark, CI_WATCH, tmp_path)
    assert_stall_tripped(result, tmp_path)
    assert "process tree" in result.stderr
    assert not list((tmp_path / "ci-watchdog").glob(".tmp-*"))


def test_output_resets_timer(mark):
    script = "for i in 1 2 3 4 5 6; do echo tick; sleep 0.6; done"
    result = run_watch(mark, [*STALL_ARGS, "--", "bash", "-c", script])
    assert result.returncode == 0
    assert result.stdout.count("tick") == 6


def test_queue_heartbeat_on_stderr_resets_timer(mark):
    script = "for i in 1 2 3 4 5 6; do echo \"build-slot: queued pos 1/3 waited ${i}s\" >&2; sleep 0.6; done; echo built"
    result = run_watch(mark, [*STALL_ARGS, "--", "bash", "-c", script])
    assert result.returncode == 0
    assert "queued pos 1/3" in result.stderr
    assert "built" in result.stdout


def test_escaped_setsid_grandchild_is_reaped(mark, tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    script = f"{SETSID} bash -c 'echo $$ > {pid_file}; exec sleep 120' & sleep 120"
    result = run_watch(mark, [*STALL_ARGS, "--", "bash", "-c", script], RUNNER_TEMP=str(tmp_path))
    grandchild = int(wait_for_file(pid_file))
    assert result.returncode == 124
    assert not pid_alive(grandchild)


@pytest.mark.parametrize("code", [0, 42])
def test_exit_code_is_preserved(mark, code):
    result = run_watch(mark, ["--", "bash", "-c", f"echo out; echo err >&2; exit {code}"])
    assert result.returncode == code
    assert result.stdout == "out\n"
    assert result.stderr == "err\n"


def test_normal_exit_leaves_detached_service_running(mark, tmp_path):
    pid_file = tmp_path / "service.pid"
    script = f"{SETSID} bash -c 'echo $$ > {pid_file}; exec sleep 120' >/dev/null 2>&1 & echo done"
    result = run_watch(mark, ["--", "bash", "-c", script])
    service = int(wait_for_file(pid_file))
    try:
        assert result.returncode == 0
        assert pid_alive(service)
    finally:
        os.kill(service, signal.SIGKILL)


def test_warn_mode_warns_and_does_not_kill(mark):
    result = run_watch(
        mark,
        ["--stall", "1", "--poll", "0.2", "--", "bash", "-c", "sleep 2.6; echo finished"],
        CI_WATCHDOG_MODE="warn",
    )
    assert result.returncode == 0
    assert "::warning title=CI watchdog::no output for" in result.stdout
    assert "(warn mode)" in result.stdout
    assert "finished" in result.stdout
    assert "::error" not in result.stdout


def test_off_mode_passes_through(mark):
    result = run_watch(
        mark,
        ["--stall", "1", "--", "bash", "-c", "sleep 2; echo passthrough; exit 7"],
        CI_WATCHDOG_MODE="off",
    )
    assert result.returncode == 7
    assert result.stdout == "passthrough\n"
    assert "::" not in result.stdout


def test_missing_command_exits_127(mark):
    result = run_watch(mark, ["--", "definitely-not-a-real-command-xyz"])
    assert result.returncode == 127
    assert "cannot run" in result.stderr


def _start_wrapper(mark, command):
    return subprocess.Popen(
        [sys.executable, str(CI_WATCH), "--poll", "0.2", "--grace", "1", "--", *command],
        env=child_env(mark),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _stop(wrapper, signums):
    for signum in signums:
        wrapper.send_signal(signum)
    return wrapper.communicate(timeout=30)


def test_signal_to_wrapper_reaps_child_and_exits_143(mark, tmp_path):
    pid_file = tmp_path / "child.pid"
    script = f"{SETSID} bash -c 'echo $$ > {pid_file}; exec sleep 120' & sleep 120"
    wrapper = _start_wrapper(mark, ["bash", "-c", script])
    child = int(wait_for_file(pid_file))
    _stop(wrapper, [signal.SIGTERM])
    assert wrapper.returncode == 143
    assert not pid_alive(child)


def test_stop_twice_is_clean(mark):
    wrapper = _start_wrapper(mark, ["bash", "-c", "echo up; sleep 120"])
    assert wrapper.stdout.readline() == "up\n"
    _stop(wrapper, [signal.SIGTERM, signal.SIGTERM])
    assert wrapper.returncode == 143


def test_sigint_exit_code(mark):
    wrapper = _start_wrapper(mark, ["bash", "-c", "echo up; sleep 120"])
    assert wrapper.stdout.readline() == "up\n"
    _stop(wrapper, [signal.SIGINT])
    assert wrapper.returncode == 130


def test_signal_before_start_does_not_spawn(mark, tmp_path, monkeypatch):
    from ci_watchdog import config, monitor, signals

    class PreSignalled(signals.SignalTrap):
        def __enter__(self):
            super().__enter__()
            self.received = signal.SIGTERM
            return self

    monkeypatch.setattr(monitor, "SignalTrap", PreSignalled)
    marker = tmp_path / "spawned"
    settings = config.parse(["--", "touch", str(marker)], {})
    assert monitor.run(settings) == 143
    assert not marker.exists()


def test_reap_tree_twice_is_idempotent(mark):
    from ci_watchdog import reaper

    token = "idempotent-" + mark
    env = child_env(mark, CI_WATCHDOG_TOKEN=token)
    child = subprocess.Popen(["sleep", "120"], env=env, start_new_session=True)
    assert reaper.reap_tree(child.pid, token, 1, {os.getpid()}) == []
    child.wait(timeout=10)
    assert reaper.reap_tree(child.pid, token, 1, {os.getpid()}) == []


def test_reap_tree_refuses_own_process_group():
    from ci_watchdog import reaper

    with pytest.raises(ValueError):
        reaper.reap_tree(os.getpgrp(), "t", 1, set())


def test_reap_tree_kills_term_ignoring_process(mark):
    from ci_watchdog import reaper

    token = "stubborn-" + mark
    env = child_env(mark, CI_WATCHDOG_TOKEN=token)
    child = subprocess.Popen(
        ["bash", "-c", "trap '' TERM; echo ready; while true; do sleep 0.1; done"],
        env=env,
        start_new_session=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert child.stdout.readline() == "ready\n"
    started = time.monotonic()
    assert reaper.reap_tree(child.pid, token, 0.5, {os.getpid()}) == []
    assert time.monotonic() - started >= 0.5
    child.wait(timeout=10)
    child.stdout.close()


FLOOD_LAUNCHER = """
import os, sys
os.set_blocking(1, False)
os.execv(sys.executable, [sys.executable, sys.argv[1], "--poll", "0.2", "--grace", "1", "--",
                          "bash", "-c", "head -c 3000000 /dev/zero | tr '\\\\0' x; echo finished >&2"])
"""


def test_full_nonblocking_stdout_does_not_break_the_run(mark):
    wrapper = subprocess.Popen(
        [sys.executable, "-c", FLOOD_LAUNCHER, str(CI_WATCH)],
        env=child_env(mark),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    returncode = wrapper.wait(timeout=30)
    stderr = wrapper.stderr.read()
    wrapper.stdout.close()
    wrapper.stderr.close()
    assert returncode == 0, stderr
    assert "Traceback" not in stderr
    assert "finished" in stderr


def test_sink_swallows_any_oserror():
    from ci_watchdog import monitor

    read_fd, write_fd = os.pipe()
    os.set_blocking(write_fd, False)
    os.close(read_fd)

    class Stream:
        def fileno(self):
            return write_fd

    sink = monitor._Sink(Stream())
    sink.write(b"x")
    sink.write(b"y")
    os.close(write_fd)
    sink.write(b"z")


def test_unexpected_error_in_supervise_reaps_the_tree(mark, monkeypatch):
    from ci_watchdog import config, monitor

    def explode(self):
        raise RuntimeError("supervision bug")

    monkeypatch.setattr(monitor._Run, "supervise", explode)
    settings = config.parse(["--", "bash", "-c", f"echo ${{{MARK_VAR}}} >/dev/null; sleep 120"], {})
    with monkeypatch.context() as scoped:
        scoped.setenv(MARK_VAR, mark)
        with pytest.raises(RuntimeError):
            monitor.run(settings)
    assert wait_for_census(mark) == []
