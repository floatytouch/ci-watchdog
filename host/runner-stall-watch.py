#!/usr/bin/env python3
"""Host backstop: kill the step tree of a runner whose job log has gone quiet."""

import argparse
import os
import select
import sys
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))

from ci_watchdog import diagnostics, hostwatch, reaper  # noqa: E402
from ci_watchdog.config import EXIT_CONFIG_ERROR  # noqa: E402
from ci_watchdog.signals import SignalTrap  # noqa: E402

DEFAULT_STALL_SECONDS = 1500
DEFAULT_POLL_SECONDS = 15
DEFAULT_GRACE_SECONDS = 30
SNAPSHOT_DEADLINE_SECONDS = 5
WATCHDOG_DIR_NAME = "_watchdog"
MODES = ("kill", "warn")


def _log(message: str) -> None:
    sys.stdout.write(f"runner-stall-watch: {message}\n")
    sys.stdout.flush()


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--runner-root", action="append", default=[], metavar="DIR")
    parser.add_argument("--stall", type=float, default=DEFAULT_STALL_SECONDS)
    parser.add_argument("--poll", type=float, default=DEFAULT_POLL_SECONDS)
    parser.add_argument("--grace", type=float, default=DEFAULT_GRACE_SECONDS)
    parser.add_argument("--mode", choices=MODES, default="kill")
    parser.add_argument("--once", action="store_true", help="run one sweep and exit")
    return parser.parse_args(argv)


def validate(args) -> None:
    if not args.runner_root:
        raise SystemExit(_config_error("at least one --runner-root is required"))
    for root in args.runner_root:
        if not os.path.isdir(root):
            raise SystemExit(_config_error(f"--runner-root {root!r} is not a directory"))
    if args.stall <= 0 or args.poll <= 0 or args.grace < 0:
        raise SystemExit(_config_error("--stall and --poll must be > 0 and --grace >= 0"))


def _config_error(message: str) -> int:
    sys.stderr.write(f"runner-stall-watch: {message}\n")
    return EXIT_CONFIG_ERROR


def report_path(worker: hostwatch.Worker) -> str:
    return os.path.join(worker.runner_root, WATCHDOG_DIR_NAME, f"stall-{worker.pid}.txt")


def _still_stalled(worker, args) -> Optional[float]:
    """Re-check right before acting: returns the idle time if the stall still holds."""
    if hostwatch.start_time(worker.pid) != worker.started:
        _log(f"worker {worker.pid} changed identity (pid reused); not killing")
        return None
    idle = hostwatch.idle_seconds(worker.runner_root, time.time())
    if idle is None or idle < args.stall:
        _log(f"worker {worker.pid} showed progress again; not killing")
        return None
    return idle


def _write_report(worker, text: str) -> None:
    try:
        diagnostics.atomic_write_text(report_path(worker), text)
    except OSError as error:
        _log(f"ERROR worker {worker.pid}: cannot write report {report_path(worker)}: {error}")
        return
    _log(f"worker {worker.pid} report {report_path(worker)}")


def _snapshot(worker, pids, idle: float) -> str:
    """Process tree taken before the kill; a failure here must never block the kill."""
    try:
        return diagnostics.build_report(
            pids, f"runner worker {worker.pid}", idle,
            include_jvm=False, deadline_seconds=SNAPSHOT_DEADLINE_SECONDS,
        )
    except Exception as error:  # noqa: BLE001
        return f"(snapshot failed: {type(error).__name__}: {error})\n"


def handle_stall(worker, idle: float, args) -> None:
    idle = _still_stalled(worker, args)
    if idle is None:
        return
    pids = hostwatch.step_pids(worker.pid)
    text = _snapshot(worker, pids, idle)
    _log(f"worker {worker.pid} idle {idle:.0f}s")
    if args.mode == "kill":
        _kill_step(worker, args)
    _write_report(worker, f"host-watchdog-mode: {args.mode}\n{text}")


def _kill_step(worker, args) -> None:
    survivors = reaper.terminate_pids(lambda: hostwatch.step_pids(worker.pid), args.grace)
    if survivors:
        _log(f"ERROR could not kill pids {survivors} of worker {worker.pid}")
        return
    _log(f"killed step tree of worker {worker.pid}")


def _inspect_worker(worker, args, warned: dict, now: float) -> None:
    if not hostwatch.step_pids(worker.pid):
        return
    idle = hostwatch.idle_seconds(worker.runner_root, now)
    if idle is None:
        _log(f"worker {worker.pid}: no job log found, skipping")
        return
    if idle < args.stall:
        return
    if args.mode == "warn" and now - warned.get(worker.pid, 0) < args.stall:
        return
    warned[worker.pid] = now
    handle_stall(worker, idle, args)


def sweep(args, warned: dict) -> None:
    now = time.time()
    for worker in hostwatch.find_workers(args.runner_root):
        try:
            _inspect_worker(worker, args, warned, now)
        except Exception as error:  # noqa: BLE001 - one bad runner must not stop the daemon
            _log(f"ERROR worker {worker.pid}: {type(error).__name__}: {error}")


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    validate(args)
    warned: dict = {}
    with SignalTrap() as trap:
        while trap.received is None:
            sweep(args, warned)
            if args.once:
                return 0
            select.select([trap.wake_fd], [], [], args.poll)
            trap.drain_wakeups()
    return 0


if __name__ == "__main__":
    sys.exit(main())
