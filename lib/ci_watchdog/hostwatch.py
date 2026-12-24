"""Discover GitHub Actions runner workers and their stalled step processes."""

import glob
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Set

from .reaper import PROC_ROOT, VANISHED, is_zombie

WORKER_NAMES = ("Runner.Worker", "Runner.Worker.dll")
PROTECTED_NAMES = WORKER_NAMES + ("Runner.Listener", "Runner.Listener.dll")
TRACKING_ENV_NAME = "RUNNER_TRACKING_ID"
PAGES_PATTERN = os.path.join("_diag", "pages", "*.log")
WORKER_LOG_PATTERN = os.path.join("_diag", "Worker_*.log")
ARGUMENT_WINDOW = 2
STAT_START_TIME_INDEX = 19


@dataclass(frozen=True)
class Worker:
    pid: int
    runner_root: str
    started: Optional[int] = None


def _read_bytes(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except VANISHED:
        return None


def _cmdline(pid: int) -> List[str]:
    raw = _read_bytes(f"{PROC_ROOT}/{pid}/cmdline")
    if not raw:
        return []
    return [part.decode(errors="replace") for part in raw.split(b"\0") if part]


def _is_named(arguments: List[str], names) -> bool:
    return any(os.path.basename(argument) in names for argument in arguments[:ARGUMENT_WINDOW])


def _cwd(pid: int) -> Optional[str]:
    try:
        return os.path.realpath(os.readlink(f"{PROC_ROOT}/{pid}/cwd"))
    except VANISHED:
        return None


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + os.sep)


def _owning_root(pid: int, arguments: List[str], roots: List[str]) -> Optional[str]:
    locations = [_cwd(pid) or ""]
    locations += [os.path.realpath(argument) for argument in arguments[:ARGUMENT_WINDOW]]
    for root in roots:
        if any(_under(location, root) for location in locations if location):
            return root
    return None


def _all_pids() -> List[int]:
    return [int(name) for name in os.listdir(PROC_ROOT) if name.isdigit()]


def find_workers(runner_roots: List[str]) -> List[Worker]:
    roots = [os.path.realpath(root) for root in runner_roots]
    workers = []
    for pid in _all_pids():
        arguments = _cmdline(pid)
        if not _is_named(arguments, WORKER_NAMES):
            continue
        root = _owning_root(pid, arguments, roots)
        if root is not None:
            workers.append(Worker(pid=pid, runner_root=root, started=start_time(pid)))
    return workers


def start_time(pid: int) -> Optional[int]:
    """Process start time in clock ticks (stat field 22); identifies a pid across reuse."""
    raw = _read_bytes(f"{PROC_ROOT}/{pid}/stat")
    if not raw:
        return None
    fields = raw[raw.rfind(b")") + 2 :].split()
    if len(fields) <= STAT_START_TIME_INDEX:
        return None
    return int(fields[STAT_START_TIME_INDEX])


def _parent_map() -> Dict[int, int]:
    parents = {}
    for pid in _all_pids():
        raw = _read_bytes(f"{PROC_ROOT}/{pid}/stat")
        if not raw:
            continue
        fields = raw[raw.rfind(b")") + 2 :].split()
        if len(fields) > 1:
            parents[pid] = int(fields[1])
    return parents


def descendants(root_pid: int) -> Set[int]:
    parents = _parent_map()
    found: Set[int] = set()
    frontier = {root_pid}
    while frontier:
        children = {pid for pid, parent in parents.items() if parent in frontier}
        frontier = children - found
        found |= children
    return {pid for pid in found if not is_zombie(pid)}


def _tracking_id(pid: int) -> Optional[str]:
    raw = _read_bytes(f"{PROC_ROOT}/{pid}/environ")
    if raw is None:
        return None
    prefix = f"{TRACKING_ENV_NAME}=".encode()
    for entry in raw.split(b"\0"):
        if entry.startswith(prefix):
            return entry[len(prefix) :].decode(errors="replace")
    return None


def _is_protected(pid: int) -> bool:
    return _is_named(_cmdline(pid), PROTECTED_NAMES)


def step_pids(worker_pid: int) -> Set[int]:
    """Every process of the running step, including children that escaped via setsid."""
    children = descendants(worker_pid)
    tracking_ids = {_tracking_id(pid) for pid in children} - {None}
    found = set(children)
    if tracking_ids:
        for pid in _all_pids():
            if pid != worker_pid and _tracking_id(pid) in tracking_ids:
                found.add(pid)
    return {pid for pid in found if not is_zombie(pid) and not _is_protected(pid)}


def idle_seconds(runner_root: str, now: float) -> Optional[float]:
    logs = glob.glob(os.path.join(runner_root, PAGES_PATTERN))
    if not logs:
        logs = glob.glob(os.path.join(runner_root, WORKER_LOG_PATTERN))
    mtimes = []
    for log in logs:
        try:
            mtimes.append(os.stat(log).st_mtime)
        except FileNotFoundError:
            continue
    if not mtimes:
        return None
    return now - max(mtimes)
