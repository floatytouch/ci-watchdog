import os
import signal
import subprocess
import sys
import time

from support import REPO_ROOT, child_env, pid_alive, wait_for_file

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
    step_script = f"setsid bash -c 'echo $$ > {grand_pid}; exec sleep 300' & echo $$ > {step_pid}; wait"
    worker = _spawn_named(mark, runner, "Runner.Worker", [sys.executable, "-c", WORKER_SCRIPT, step_script])
    listener = _spawn_named(mark, runner, "Runner.Listener", ["sleep", "300"])
    return runner, worker, listener, int(wait_for_file(step_pid)), int(wait_for_file(grand_pid))


def _stop_all(*processes):
    for process in processes:
        if process.poll() is None:
            process.send_signal(signal.SIGKILL)
        process.wait(timeout=10)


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
    result = subprocess.run(
        ["bash", str(HOOK), str(tmp_path)], env=child_env(mark), capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0
    assert result.stdout == ""
