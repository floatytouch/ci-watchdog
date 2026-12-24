"""Prove the stall test is not born green: break the stall check and watch it fail."""

import shutil

import pytest

from scenarios import assert_stall_tripped, run_stall_scenario
from support import REPO_ROOT

STALL_CHECK = "if idle >= self.config.stall_seconds:"
DISABLED_CHECK = "if False:"


def _mutant_entrypoint(tmp_path):
    mutant_root = tmp_path / "mutant"
    shutil.copytree(REPO_ROOT / "lib", mutant_root / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    (mutant_root / "bin").mkdir()
    shutil.copy(REPO_ROOT / "bin" / "ci-watch", mutant_root / "bin" / "ci-watch")
    monitor = mutant_root / "lib" / "ci_watchdog" / "monitor.py"
    source = monitor.read_text()
    assert STALL_CHECK in source, "mutation target moved; update the probe"
    monitor.write_text(source.replace(STALL_CHECK, DISABLED_CHECK))
    return mutant_root / "bin" / "ci-watch"


def test_stall_test_fails_when_stall_check_is_disabled(mark, tmp_path):
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    result = run_stall_scenario(mark, _mutant_entrypoint(tmp_path), runner_temp)
    with pytest.raises(AssertionError):
        assert_stall_tripped(result, runner_temp)
