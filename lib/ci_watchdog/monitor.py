"""Run a command, stream its output, and enforce the no-progress deadline."""

import os
import selectors
import subprocess
import sys
import time
import uuid
from typing import Dict, Optional

from . import diagnostics, reaper
from .config import EXIT_STALL, Config
from .signals import SignalTrap, exit_code_for

READ_CHUNK_BYTES = 65536
EXIT_COMMAND_NOT_FOUND = 127
EXIT_COMMAND_NOT_EXECUTABLE = 126
OFF_MODE_POLL_SECONDS = 0.2
SIGNAL_REAP_GRACE_CAP_SECONDS = 5.0


class SpawnFailure(Exception):
    """The command could not be started; carries the exit code to return."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


def _popen(command, **options) -> subprocess.Popen:
    try:
        return subprocess.Popen(command, **options)
    except OSError as error:
        sys.stderr.write(f"ci-watch: cannot run {command[0]!r}: {error}\n")
        raise SpawnFailure(_spawn_error_code(error)) from error


def _spawn_error_code(error: OSError) -> int:
    if isinstance(error, PermissionError):
        return EXIT_COMMAND_NOT_EXECUTABLE
    return EXIT_COMMAND_NOT_FOUND


def _child_exit_code(returncode: int) -> int:
    if returncode < 0:
        return exit_code_for(-returncode)
    return returncode


def _announce(stream, text: str) -> None:
    try:
        stream.write(text if text.endswith("\n") else text + "\n")
        stream.flush()
    except (OSError, ValueError):
        # A closed or full console must never stop the watchdog from killing a stall.
        pass


class _Sink:
    """Forwards bytes to a binary stream and stops quietly if it breaks or fills up."""

    def __init__(self, stream) -> None:
        self._fd = stream.fileno()

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        try:
            while self._fd is not None and view:
                written = os.write(self._fd, view)
                view = view[written:]
        except (OSError, ValueError):
            self._fd = None


class _Run:
    """State of one supervised child process in kill or warn mode."""

    def __init__(self, config: Config, trap: SignalTrap) -> None:
        self.config = config
        self.trap = trap
        self.token = str(uuid.uuid4())
        self.command_text = " ".join(config.command)
        self._command_annotation = diagnostics.escape_annotation(self.command_text)
        self.last_progress = time.monotonic()
        self.selector = selectors.DefaultSelector()
        self.sinks: Dict[int, _Sink] = {}
        self.proc: Optional[subprocess.Popen] = None

    def spawn(self) -> None:
        env = dict(os.environ)
        env[reaper.TOKEN_ENV_NAME] = self.token
        self.proc = _popen(
            self.config.command,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=True,
        )
        self._register(self.proc.stdout, sys.stdout.buffer)
        self._register(self.proc.stderr, sys.stderr.buffer)
        self.selector.register(self.trap.wake_fd, selectors.EVENT_READ, None)

    def _register(self, pipe, destination) -> None:
        fd = pipe.fileno()
        os.set_blocking(fd, False)
        self.sinks[fd] = _Sink(destination)
        self.selector.register(fd, selectors.EVENT_READ, fd)

    def _pump(self, fd: int) -> None:
        try:
            data = os.read(fd, READ_CHUNK_BYTES)
        except BlockingIOError:
            return
        if not data:
            self.selector.unregister(fd)
            return
        self.last_progress = time.monotonic()
        self.sinks[fd].write(data)

    def _handle_events(self, timeout: float) -> None:
        for key, _mask in self.selector.select(timeout=timeout):
            if key.data is None:
                self.trap.drain_wakeups()
            else:
                self._pump(key.data)

    def drain_readable(self) -> None:
        open_fds = [fd for fd in self.sinks if self._is_registered(fd)]
        for fd in open_fds:
            while self._is_registered(fd) and self._has_data(fd):
                self._pump(fd)

    def _is_registered(self, fd: int) -> bool:
        try:
            self.selector.get_key(fd)
        except KeyError:
            return False
        return True

    def _has_data(self, fd: int) -> bool:
        ready = self.selector.select(timeout=0)
        return any(key.data == fd for key, _mask in ready)

    def _live_pids(self):
        return reaper.list_matching_pids(self.proc.pid, self.token, {os.getpid()})

    def _report_stall(self, idle: float) -> list:
        pids = self._live_pids()
        text = diagnostics.build_report(pids, self.command_text, idle)
        _announce(sys.stderr, diagnostics.fence_workflow_commands(text))
        try:
            path = diagnostics.write_report(text, self.config.diag_dir)
        except OSError as error:
            _announce(sys.stderr, f"ci-watchdog: could not write diagnostics: {error}")
            return pids
        if path:
            _announce(sys.stderr, f"ci-watchdog: diagnostics written to {path}")
        return pids

    def _on_stall(self, idle: float) -> Optional[int]:
        label = "no output for {:.0f}s".format(idle)
        if self.config.mode == "warn":
            _announce(sys.stdout, f"::warning title=CI watchdog::{label} (warn mode): {self._command_annotation}")
            self._report_stall(idle)
            self.last_progress = time.monotonic()
            return None
        _announce(sys.stdout, f"::error title=CI watchdog::{label}: {self._command_annotation}")
        self._report_stall(idle)
        self._terminate()
        return EXIT_STALL

    def _terminate(self, grace_seconds: Optional[float] = None) -> None:
        if grace_seconds is None:
            grace_seconds = self.config.grace_seconds
        survivors = reaper.reap_tree(self.proc.pid, self.token, grace_seconds, {os.getpid()})
        self.proc.wait()
        self.drain_readable()
        if survivors:
            _announce(sys.stdout, f"::error::ci-watchdog could not kill pids {survivors}")

    def _on_signal(self, signum: int) -> int:
        try:
            os.kill(self.proc.pid, signum)
        except ProcessLookupError:
            pass
        self._terminate(min(self.config.grace_seconds, SIGNAL_REAP_GRACE_CAP_SECONDS))
        return exit_code_for(signum)

    def supervise(self) -> int:
        while True:
            self._handle_events(self.config.poll_seconds)
            if self.trap.received is not None:
                return self._on_signal(self.trap.received)
            returncode = self.proc.poll()
            if returncode is not None:
                self.drain_readable()
                return _child_exit_code(returncode)
            idle = time.monotonic() - self.last_progress
            if idle >= self.config.stall_seconds:
                code = self._on_stall(idle)
                if code is not None:
                    return code

    def cleanup_after_abnormal_exit(self) -> None:
        """Last resort when supervision raised: leave neither child nor escapees behind."""
        if self.proc is None:
            return
        try:
            reaper.reap_tree(
                self.proc.pid, self.token, SIGNAL_REAP_GRACE_CAP_SECONDS, {os.getpid()}
            )
            self.proc.wait()
        except Exception as error:  # noqa: BLE001 - cleanup must not mask the original error
            sys.stderr.write(f"ci-watch: cleanup after abnormal exit failed: {error}\n")

    def close(self) -> None:
        self.selector.close()
        for pipe in (self.proc.stdout, self.proc.stderr) if self.proc else ():
            pipe.close()


def _run_off_mode(config: Config, trap: SignalTrap) -> int:
    proc = _popen(config.command)
    forwarded = False
    while True:
        try:
            return _child_exit_code(proc.wait(timeout=OFF_MODE_POLL_SECONDS))
        except subprocess.TimeoutExpired:
            pass
        if trap.received is not None and not forwarded:
            proc.send_signal(trap.received)
            forwarded = True


def _run_supervised(config: Config, trap: SignalTrap) -> int:
    run = _Run(config, trap)
    completed = False
    try:
        run.spawn()
        code = run.supervise()
        completed = True
        return code
    finally:
        if not completed:
            run.cleanup_after_abnormal_exit()
        run.close()


def run(config: Config) -> int:
    with SignalTrap() as trap:
        if trap.received is not None:
            return exit_code_for(trap.received)
        try:
            if config.mode == "off":
                return _run_off_mode(config, trap)
            return _run_supervised(config, trap)
        except SpawnFailure as failure:
            return failure.exit_code
