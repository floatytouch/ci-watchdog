"""Reusable scenarios so the real tool and the mutation probe share one assertion."""

from support import run_watch

STALL_ARGS = ["--stall", "2", "--poll", "0.2", "--grace", "1"]


def run_stall_scenario(mark, entrypoint, runner_temp):
    return run_watch(
        mark,
        [*STALL_ARGS, "--", "bash", "-c", "echo started; sleep 6"],
        entrypoint=entrypoint,
        RUNNER_TEMP=str(runner_temp),
    )


def assert_stall_tripped(result, runner_temp):
    assert result.returncode == 124, (result.returncode, result.stdout, result.stderr)
    assert "::error title=CI watchdog::" in result.stdout
    reports = list((runner_temp / "ci-watchdog").glob("stall-*.txt"))
    assert len(reports) == 1
