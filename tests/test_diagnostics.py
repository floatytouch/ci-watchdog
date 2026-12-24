import time

from ci_watchdog import diagnostics


def test_escape_annotation_covers_percent_and_newlines():
    assert diagnostics.escape_annotation("a%b\r\nc\nd") == "a%25b%0D%0Ac%0Ad"


def test_fence_wraps_dump_between_matching_tokens():
    lines = diagnostics.fence_workflow_commands("::error::injected").splitlines()
    assert lines[0].startswith("::stop-commands::")
    token = lines[0][len("::stop-commands::"):]
    assert lines[1] == "::error::injected"
    assert lines[2] == f"::{token}::"


def test_fence_tokens_are_random():
    first = diagnostics.fence_workflow_commands("x").splitlines()[0]
    second = diagnostics.fence_workflow_commands("x").splitlines()[0]
    assert first != second


def test_deadline_caps_a_slow_command():
    deadline = diagnostics.Deadline(0.5)
    started = time.monotonic()
    assert diagnostics._run_text(["sleep", "30"], 30, deadline) is None
    assert time.monotonic() - started < 5


def test_expired_deadline_skips_commands():
    deadline = diagnostics.Deadline(0)
    assert diagnostics._run_text(["echo", "hi"], 5, deadline) is None


def test_report_with_many_jvms_respects_overall_deadline(monkeypatch):
    calls = []

    def slow_dump(pid, deadline=None):
        calls.append(pid)
        time.sleep(0.4)
        return "dump\n"

    monkeypatch.setattr(diagnostics, "jvm_pids", lambda pids, deadline=None: list(range(8)))
    monkeypatch.setattr(diagnostics, "jvm_thread_dump", slow_dump)
    started = time.monotonic()
    text = diagnostics.build_report([1], "cmd", 5, deadline_seconds=1.0)
    assert time.monotonic() - started < 3
    assert len(calls) < 8
    assert "diagnostic deadline reached" in text
