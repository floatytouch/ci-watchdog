"""Process-tree and JVM thread-dump capture for stalled commands."""

import os
import signal
import subprocess
import tempfile
import time
from typing import Iterable, List, Optional

JVM_DUMP_TIMEOUT_SECONDS = 15
PS_TIMEOUT_SECONDS = 15
DIAGNOSTIC_DEADLINE_SECONDS = 20
MIN_COMMAND_SECONDS = 0.2
PS_COLUMNS = "pid,ppid,pgid,stat,etime,pcpu,args"
TOKEN_BYTES = 16


class Deadline:
    """One shared time budget so many slow diagnostic commands cannot delay a kill."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self._end - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() < MIN_COMMAND_SECONDS


def _run_text(command: List[str], timeout: float, deadline: Optional[Deadline] = None) -> Optional[str]:
    if deadline is not None:
        if deadline.expired():
            return None
        timeout = min(timeout, deadline.remaining())
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, errors="replace"
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def escape_annotation(text: str) -> str:
    """Make text safe inside a single workflow-command line."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def fence_workflow_commands(text: str) -> str:
    """Stop the runner from interpreting '::' commands inside raw dumps."""
    token = os.urandom(TOKEN_BYTES).hex()
    body = text if text.endswith("\n") else text + "\n"
    return f"::stop-commands::{token}\n{body}::{token}::\n"


def process_tree_text(pids: Iterable[int], deadline: Optional[Deadline] = None) -> str:
    pid_list = sorted(set(pids))
    if not pid_list:
        return "(no live processes)\n"
    joined = ",".join(str(pid) for pid in pid_list)
    output = _run_text(["ps", "-o", PS_COLUMNS, "-p", joined], PS_TIMEOUT_SECONDS, deadline)
    if output is None:
        return f"(ps failed for pids {joined})\n"
    return output


def jvm_pids(pids: Iterable[int], deadline: Optional[Deadline] = None) -> List[int]:
    pid_list = sorted(set(pids))
    if not pid_list:
        return []
    joined = ",".join(str(pid) for pid in pid_list)
    output = _run_text(["ps", "-o", "pid=,comm=,args=", "-p", joined], PS_TIMEOUT_SECONDS, deadline)
    if output is None:
        return []
    found = []
    for line in output.splitlines():
        fields = line.split(None, 2)
        if len(fields) < 2:
            continue
        executable = os.path.basename(fields[1])
        arguments = fields[2].split() if len(fields) > 2 else []
        first_argument = os.path.basename(arguments[0]) if arguments else ""
        if executable == "java" or first_argument == "java":
            found.append(int(fields[0]))
    return found


def jvm_thread_dump(pid: int, deadline: Optional[Deadline] = None) -> str:
    for tool in (["jcmd", str(pid), "Thread.print", "-l"], ["jstack", str(pid)]):
        output = _run_text(tool, JVM_DUMP_TIMEOUT_SECONDS, deadline)
        if output:
            return output
    try:
        os.kill(pid, signal.SIGQUIT)
    except OSError as error:
        return f"(no thread dump: jcmd and jstack failed, SIGQUIT failed: {error})\n"
    return "(jcmd and jstack failed; sent SIGQUIT, the dump goes to the JVM's own stdout)\n"


def build_report(
    pids: Iterable[int],
    command_text: str,
    idle_seconds: float,
    include_jvm: bool = True,
    deadline_seconds: float = DIAGNOSTIC_DEADLINE_SECONDS,
) -> str:
    deadline = Deadline(deadline_seconds)
    pid_list = sorted(set(pids))
    parts = [
        f"ci-watchdog stall report: no output for {idle_seconds:.0f}s\n",
        f"command: {command_text}\n",
        "\n== process tree ==\n",
        process_tree_text(pid_list, deadline),
    ]
    if not include_jvm:
        return "".join(parts)
    for pid in jvm_pids(pid_list, deadline):
        parts.append(f"\n== JVM thread dump (pid {pid}) ==\n")
        if deadline.expired():
            parts.append("(skipped: diagnostic deadline reached)\n")
            continue
        parts.append(jvm_thread_dump(pid, deadline))
    return "".join(parts)


def atomic_write_text(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    handle, temp_path = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    except BaseException:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise


def write_report(text: str, diag_dir: str) -> Optional[str]:
    if not diag_dir:
        return None
    name = f"stall-{os.getpid()}-{int(time.time())}.txt"
    path = os.path.join(diag_dir, name)
    atomic_write_text(path, text)
    return path
