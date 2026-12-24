import os
import signal
import subprocess
import sys
import time

import pytest

from support import REPO_ROOT, SETSID, child_env, pid_alive, wait_for_file

requires_proc = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="Layer A reads /proc (Linux only)")
WATCH = REPO_ROOT / "host" / "runner-stall-watch.py"
HOOK = REPO_ROOT / "host" / "job-completed-watchdog.sh"
TRACKING_ID = "github_test-tracking-id"
STALE_SECONDS = 2000

WORKER_SCRIPT = """
import subprocess, sys, time
step = subprocess.Popen(["bash", "-c", sys.argv[1]])
step.wait()
time.sleep(120)
"""


def _make_runner(tmp_path):
    runner = tmp_path / "runner"
    (runner / "bin").mkdir(parents=True)
    pages = runner / "_diag" / "pages"
    pages.mkdir(parents=True)
    page = pages / "page.log"
    page.write_text("old log\n")
    stale = time.time() - STALE_SECONDS
    os.utime(page, (stale, stale))
    return runner


def _spawn_named(mark, runner, name, args):
    shell = f'exec -a "{runner}/bin/{name}" "$@"'
    return subprocess.Popen(
        ["bash", "-c", shell, "bash", *args],
        cwd=runner / "bin",
        env=child_env(mark, RUNNER_TRACKING_ID=TRACKING_ID),
        start_new_session=True,
    )


def _run_watch(mark, runner, *extra):
    return subprocess.run(
        [sys.executable, str(WATCH), "--once", "--runner-root", str(runner), "--grace", "1", *extra],
        env=child_env(mark),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _start_fake_runner(mark, tmp_path):
    runner = _make_runner(tmp_path)
    step_pid, grand_pid = tmp_path / "step.pid", tmp_path / "grand.pid"
    step_script = f"{SETSID} bash -c 'echo $$ > {grand_pid}; exec sleep 300' & echo $$ > {step_pid}; wait"
    worker = _spawn_named(mark, runner, "Runner.Worker", [sys.executable, "-c", WORKER_SCRIPT, step_script])
    listener = _spawn_named(mark, runner, "Runner.Listener", ["sleep", "300"])
    return runner, worker, listener, int(wait_for_file(step_pid)), int(wait_for_file(grand_pid))


def _stop_all(*processes):
    for process in processes:
        if process.poll() is None:
            process.send_signal(signal.SIGKILL)
        process.wait(timeout=10)


@requires_proc
def test_once_kills_step_tree_but_spares_worker_and_listener(mark, tmp_path):
    runner, worker, listener, step, grandchild = _start_fake_runner(mark, tmp_path)
    try:
        result = _run_watch(mark, runner)
        assert result.returncode == 0, result.stderr
        assert not pid_alive(step)
        assert not pid_alive(grandchild)
        assert pid_alive(worker.pid)
        assert pid_alive(listener.pid)
        report = runner / "_watchdog" / f"stall-{worker.pid}.txt"
        assert "process tree" in report.read_text()
        assert not list((runner / "_watchdog").glob(".tmp-*"))
        hook = subprocess.run(
            ["bash", str(HOOK), str(runner)], capture_output=True, text=True, timeout=30, env=child_env(mark)
        )
        assert hook.returncode == 0, hook.stderr
        assert "::error title=CI runner watchdog::" in hook.stdout
        assert "process tree" in hook.stdout
        assert not report.exists()
    finally:
        _stop_all(worker, listener)


@requires_proc
def test_fresh_log_is_left_alone(mark, tmp_path):
    runner, worker, listener, step, grandchild = _start_fake_runner(mark, tmp_path)
    try:
        os.utime(runner / "_diag" / "pages" / "page.log", None)
        result = _run_watch(mark, runner)
        assert result.returncode == 0
        assert pid_alive(step) and pid_alive(grandchild)
        assert not (runner / "_watchdog").exists()
    finally:
        os.kill(step, signal.SIGKILL)
        os.kill(grandchild, signal.SIGKILL)
        _stop_all(worker, listener)


@requires_proc
def test_warn_mode_reports_without_killing(mark, tmp_path):
    runner, worker, listener, step, grandchild = _start_fake_runner(mark, tmp_path)
    try:
        result = _run_watch(mark, runner, "--mode", "warn")
        assert result.returncode == 0
        assert pid_alive(step) and pid_alive(grandchild)
        assert (runner / "_watchdog" / f"stall-{worker.pid}.txt").exists()
    finally:
        os.kill(step, signal.SIGKILL)
        os.kill(grandchild, signal.SIGKILL)
        _stop_all(worker, listener)


@requires_proc
def test_falls_back_to_worker_logs_when_pages_empty(mark, tmp_path):
    runner, worker, listener, step, grandchild = _start_fake_runner(mark, tmp_path)
    try:
        (runner / "_diag" / "pages" / "page.log").unlink()
        worker_log = runner / "_diag" / "Worker_20250101.log"
        worker_log.write_text("old\n")
        stale = time.time() - STALE_SECONDS
        os.utime(worker_log, (stale, stale))
        assert _run_watch(mark, runner).returncode == 0
        assert not pid_alive(step)
    finally:
        _stop_all(worker, listener)


def test_requires_runner_root(mark, tmp_path):
    result = subprocess.run(
        [sys.executable, str(WATCH), "--once"], env=child_env(mark), capture_output=True, text=True
    )
    assert result.returncode == 2
    result = subprocess.run(
        [sys.executable, str(WATCH), "--once", "--runner-root", str(tmp_path / "missing")],
        env=child_env(mark),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2


def test_hook_requires_absolute_root(mark):
    result = subprocess.run(
        ["bash", str(HOOK)], env=child_env(mark), capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 2
    assert "absolute path" in result.stderr


def test_hook_is_silent_without_reports(mark, tmp_path):
    (tmp_path / "_watchdog").mkdir()
    result = subprocess.run(
        ["bash", str(HOOK), str(tmp_path)], env=child_env(mark), capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


def test_hook_warns_when_watchdog_dir_missing(mark, tmp_path):
    result = subprocess.run(
        ["bash", str(HOOK), str(tmp_path)], env=child_env(mark), capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert "WARNING no _watchdog directory" in result.stderr


def _run_hook(mark, runner):
    return subprocess.run(
        ["bash", str(HOOK), str(runner)], env=child_env(mark), capture_output=True, text=True, timeout=30
    )


def test_hook_fences_dump_and_is_mode_aware(mark, tmp_path):
    watchdog = tmp_path / "_watchdog"
    watchdog.mkdir()
    (watchdog / "stall-1.txt").write_text("host-watchdog-mode: warn\n::error::injected\n")
    (watchdog / "stall-2.txt").write_text("host-watchdog-mode: kill\nbody\n")
    result = _run_hook(mark, tmp_path)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "::error title=CI runner watchdog::host watchdog flagged a stalled step (report: stall-1.txt)" in lines
    assert "::error title=CI runner watchdog::host watchdog killed a stalled step (report: stall-2.txt)" in lines
    start = next(line for line in lines if line.startswith("::stop-commands::"))
    token = start[len("::stop-commands::"):]
    assert len(token) == 32
    assert lines.index("::error::injected") > lines.index(start)
    assert lines.index(f"::{token}::") > lines.index("::error::injected")


def test_sourcing_hook_does_not_change_shell_options(mark, tmp_path):
    result = subprocess.run(
        ["bash", "-c", f'source "{HOOK}"; [[ $- != *e* ]] && [[ $- != *u* ]] && echo options-untouched'],
        env=child_env(mark), capture_output=True, text=True, timeout=30,
    )
    assert result.stdout.strip() == "options-untouched", result.stderr


def _load_watch_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("runner_stall_watch_under_test", WATCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Args:
    mode = "kill"
    stall = 1000
    grace = 1
    runner_root = []


@requires_proc
def test_unwritable_watchdog_dir_does_not_prevent_kill(mark, tmp_path):
    runner, worker, listener, step, grandchild = _start_fake_runner(mark, tmp_path)
    try:
        (runner / "_watchdog").write_text("a file where the report directory should be\n")
        result = _run_watch(mark, runner)
        assert result.returncode == 0, result.stderr
        assert "cannot write report" in result.stdout
        assert not pid_alive(step)
        assert not pid_alive(grandchild)
        assert pid_alive(worker.pid)
    finally:
        _stop_all(worker, listener)


def test_sweep_survives_a_failing_worker(monkeypatch, capsys):
    module = _load_watch_module()
    workers = [module.hostwatch.Worker(pid=11, runner_root="/r1"), module.hostwatch.Worker(pid=12, runner_root="/r2")]
    inspected = []

    def fake_inspect(worker, args, warned, now):
        inspected.append(worker.pid)
        if worker.pid == 11:
            raise RuntimeError("boom")

    monkeypatch.setattr(module.hostwatch, "find_workers", lambda roots: workers)
    monkeypatch.setattr(module, "_inspect_worker", fake_inspect)
    module.sweep(_Args, {})
    assert inspected == [11, 12]
    assert "worker 11: RuntimeError: boom" in capsys.readouterr().out


def _stalled_worker(monkeypatch, module, started, current_start, idle):
    killed = []
    monkeypatch.setattr(module.hostwatch, "start_time", lambda pid: current_start)
    monkeypatch.setattr(module.hostwatch, "idle_seconds", lambda root, now: idle)
    monkeypatch.setattr(module.hostwatch, "step_pids", lambda pid: {999})
    monkeypatch.setattr(module.reaper, "terminate_pids", lambda collect, grace: killed.append(collect()) or [])
    monkeypatch.setattr(module, "_write_report", lambda worker, text: None)
    module.handle_stall(module.hostwatch.Worker(pid=5, runner_root="/r", started=started), 2000, _Args)
    return killed


def test_kill_happens_when_identity_and_stall_still_hold(monkeypatch):
    module = _load_watch_module()
    assert _stalled_worker(monkeypatch, module, 100, 100, 2000) == [{999}]


def test_no_kill_when_worker_pid_was_reused(monkeypatch, capsys):
    module = _load_watch_module()
    assert _stalled_worker(monkeypatch, module, 100, 101, 2000) == []
    assert "pid reused" in capsys.readouterr().out


def test_no_kill_when_progress_resumed(monkeypatch, capsys):
    module = _load_watch_module()
    assert _stalled_worker(monkeypatch, module, 100, 100, 3) == []
    assert "progress again" in capsys.readouterr().out
