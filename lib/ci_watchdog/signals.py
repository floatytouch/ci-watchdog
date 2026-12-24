"""Trap termination signals and expose them as a flag plus a wakeable fd."""

import os
import signal
from typing import Optional

TRAPPED_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
SIGNAL_EXIT_BASE = 128


def exit_code_for(signum: int) -> int:
    return SIGNAL_EXIT_BASE + signum


class SignalTrap:
    """Records the first trapped signal; later signals are absorbed."""

    def __init__(self) -> None:
        self.received: Optional[int] = None
        self._previous_handlers = {}
        self._previous_wakeup_fd = -1
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        os.set_blocking(write_fd, False)
        self.wake_fd = read_fd
        self._write_fd = write_fd

    def _on_signal(self, signum, _frame) -> None:
        if self.received is None:
            self.received = signum

    def __enter__(self) -> "SignalTrap":
        for signum in TRAPPED_SIGNALS:
            self._previous_handlers[signum] = signal.signal(signum, self._on_signal)
        self._previous_wakeup_fd = signal.set_wakeup_fd(
            self._write_fd, warn_on_full_buffer=False
        )
        return self

    def __exit__(self, *_exc) -> None:
        signal.set_wakeup_fd(self._previous_wakeup_fd)
        for signum, handler in self._previous_handlers.items():
            signal.signal(signum, handler)
        os.close(self.wake_fd)
        os.close(self._write_fd)

    def drain_wakeups(self) -> None:
        try:
            while os.read(self.wake_fd, 4096):
                pass
        except BlockingIOError:
            pass
