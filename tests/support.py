"""Shared helpers: repo paths, hermetic child environments and a process census."""

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CI_WATCH = REPO_ROOT / "bin" / "ci-watch"
MARK_ENV_NAME = "CI_WATCH_TEST_MARK"
RUN_TIMEOUT_SECONDS = 60
CENSUS_SETTLE_SECONDS = 5.0


def new_mark() -> str:
    return uuid.uuid4().hex


def child_env(mark: str, **extra) -> dict:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("CI_WATCHDOG_") and key not in ("RUNNER_TEMP", "GITHUB_ACTIONS")
    }
    env[MARK_ENV_NAME] = mark
    env.update(extra)
    return env


def marked_pids(mark: str) -> list:
    needle = f"{MARK_ENV_NAME}={mark}".encode()
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as handle:
                if needle not in handle.read().split(b"\0"):
                    continue
            with open(f"/proc/{name}/stat", "rb") as handle:
                stat = handle.read()
        except OSError:
            continue
        if stat[stat.rfind(b")") + 2 : stat.rfind(b")") + 3] != b"Z":
            found.append(int(name))
    return found


def wait_for_census(mark: str, seconds: float = CENSUS_SETTLE_SECONDS) -> list:
    deadline = time.monotonic() + seconds
    pids = marked_pids(mark)
    while pids and time.monotonic() < deadline:
        time.sleep(0.1)
        pids = marked_pids(mark)
    return pids


def run_watch(mark: str, args, entrypoint=CI_WATCH, **env_extra):
    return subprocess.run(
        [sys.executable, str(entrypoint), *args],
        env=child_env(mark, **env_extra),
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_SECONDS,
    )


def wait_for_file(path: Path, seconds: float = 20.0) -> str:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.05)
    raise AssertionError(f"{path} was not written within {seconds}s")


def pid_alive(pid: int) -> bool:
    return pid in marked_pids_any(pid)


def marked_pids_any(pid: int) -> list:
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            stat = handle.read()
    except OSError:
        return []
    if stat[stat.rfind(b")") + 2 : stat.rfind(b")") + 3] == b"Z":
        return []
    return [pid]
