"""Find and terminate a process tree, including children that escaped via setsid."""

import os
import signal
import subprocess
import sys
import time
from typing import Iterable, List, Set

TOKEN_ENV_NAME = "CI_WATCHDOG_TOKEN"
PROC_ROOT = "/proc"
SIGKILL_WAIT_SECONDS = 3.0
REAP_POLL_SECONDS = 0.05
PS_TIMEOUT_SECONDS = 5
PS_COMMAND = ["ps", "-E", "-ax", "-ww", "-o", "pid=,pgid=,stat=,command="]
VANISHED = (ProcessLookupError, FileNotFoundError, PermissionError)


def is_zombie(pid: int) -> bool:
    try:
        with open(f"{PROC_ROOT}/{pid}/stat", "rb") as handle:
            stat = handle.read()
    except VANISHED:
        return False
    state_start = stat.rfind(b")") + 2
    return stat[state_start : state_start + 1] == b"Z"


def _has_token(pid: int, token: str) -> bool:
    needle = f"{TOKEN_ENV_NAME}={token}".encode()
    try:
        with open(f"{PROC_ROOT}/{pid}/environ", "rb") as handle:
            return needle in handle.read().split(b"\0")
    except VANISHED:
        return False


def _in_group(pid: int, pgid: int) -> bool:
    try:
        return os.getpgid(pid) == pgid
    except VANISHED:
        return False


def _linux_candidates() -> List[int]:
    return [int(name) for name in os.listdir(PROC_ROOT) if name.isdigit()]


def _linux_matches(pgid: int, token: str) -> Set[int]:
    found = set()
    for pid in _linux_candidates():
        if is_zombie(pid):
            continue
        if _in_group(pid, pgid) or _has_token(pid, token):
            found.add(pid)
    return found


def parse_ps_output(output: str, pgid: int, token: str) -> Set[int]:
    needle = f"{TOKEN_ENV_NAME}={token}"
    found = set()
    for line in output.splitlines():
        fields = line.split(None, 3)
        if len(fields) < 3 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        if fields[2].startswith("Z"):
            continue
        command = fields[3] if len(fields) > 3 else ""
        if int(fields[1]) == pgid or needle in command.split():
            found.add(int(fields[0]))
    return found


def _group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except VANISHED:
        return False
    return True


def _ps_matches(pgid: int, token: str) -> Set[int]:
    # -E makes BSD ps append each process's environment to its command so the token
    # can be matched; macOS only shows it for processes owned by the same user.
    try:
        result = subprocess.run(
            PS_COMMAND,
            capture_output=True,
            text=True,
            check=True,
            timeout=PS_TIMEOUT_SECONDS,
            errors="replace",
        )
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError) as error:
        sys.stderr.write(
            f"ci-watchdog: ps failed ({error!r}); falling back to process group {pgid} only\n"
        )
        return {pgid} if _group_exists(pgid) else set()
    return parse_ps_output(result.stdout, pgid, token)


def list_matching_pids(pgid: int, token: str, exclude_pids: Set[int]) -> Set[int]:
    if os.path.isdir(f"{PROC_ROOT}/self"):
        found = _linux_matches(pgid, token)
    else:
        found = _ps_matches(pgid, token)
    return found - set(exclude_pids)


def _signal_all(pgid: int, pids: Iterable[int], signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except VANISHED:
        pass
    for pid in pids:
        try:
            os.kill(pid, signum)
        except VANISHED:
            pass


def _wait_until_gone(pgid, token, exclude_pids, seconds) -> Set[int]:
    deadline = time.monotonic() + seconds
    while True:
        remaining = list_matching_pids(pgid, token, exclude_pids)
        if not remaining or time.monotonic() >= deadline:
            return remaining
        time.sleep(REAP_POLL_SECONDS)


def _validate_pgid(pgid: int) -> None:
    if pgid <= 1 or pgid == os.getpgrp():
        raise ValueError(f"refusing to reap process group {pgid}: not a child group")


def reap_tree(
    pgid: int, token: str, grace_seconds: float, exclude_pids: Set[int]
) -> List[int]:
    _validate_pgid(pgid)
    targets = list_matching_pids(pgid, token, exclude_pids)
    if not targets:
        return []
    _signal_all(pgid, targets, signal.SIGTERM)
    remaining = _wait_until_gone(pgid, token, exclude_pids, grace_seconds)
    if not remaining:
        return []
    _signal_all(pgid, remaining, signal.SIGKILL)
    return sorted(_wait_until_gone(pgid, token, exclude_pids, SIGKILL_WAIT_SECONDS))


def terminate_pids(collect_pids, grace_seconds: float) -> List[int]:
    """TERM, wait, then KILL whatever collect_pids() still reports; returns survivors."""
    pids = collect_pids()
    if not pids:
        return []
    _signal_pids(pids, signal.SIGTERM)
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if not _live(collect_pids()):
            return []
        time.sleep(REAP_POLL_SECONDS)
    remaining = _live(collect_pids())
    _signal_pids(remaining, signal.SIGKILL)
    deadline = time.monotonic() + SIGKILL_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not _live(collect_pids()):
            return []
        time.sleep(REAP_POLL_SECONDS)
    return sorted(_live(collect_pids()))


def _live(pids: Iterable[int]) -> Set[int]:
    return {pid for pid in pids if not is_zombie(pid)}


def _signal_pids(pids: Iterable[int], signum: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, signum)
        except VANISHED:
            pass
