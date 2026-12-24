"""Shared helpers: repo paths, hermetic child environments and a process census."""

import os
import shlex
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
SETSID_SOURCE = "import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])"
# macOS has no setsid(1); this works the same on both platforms.
SETSID = f"{shlex.quote(sys.executable)} -c {shlex.quote(SETSID_SOURCE)}"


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


def _process_table():
    """Yield (pid, state, environment-or-command bytes) for every process, on Linux or macOS."""
    if os.path.isdir("/proc/self"):
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/environ", "rb") as handle:
                    environ = handle.read()
                with open(f"/proc/{name}/stat", "rb") as handle:
                    stat = handle.read()
            except OSError:
                continue
            yield int(name), stat[stat.rfind(b")") + 2 : stat.rfind(b")") + 3].decode(), environ.replace(b"\0", b" ")
        return
    listing = subprocess.run(
        ["ps", "-E", "-ax", "-ww", "-o", "pid=,stat=,command="], capture_output=True, check=True
    ).stdout
    for line in listing.splitlines():
        fields = line.split(None, 2)
        if len(fields) >= 2 and fields[0].isdigit():
            yield int(fields[0]), fields[1].decode(), fields[2] if len(fields) > 2 else b""


def marked_pids(mark: str) -> list:
    needle = f"{MARK_ENV_NAME}={mark}".encode()
    return [
        pid
        for pid, state, text in _process_table()
        if not state.startswith("Z") and needle in text.split()
    ]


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
    return any(found == pid and not state.startswith("Z") for found, state, _text in _process_table())
