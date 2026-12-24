import json
import subprocess
import sys
import textwrap

import pytest

from support import REPO_ROOT, child_env

CHECKER = REPO_ROOT / "scripts" / "check-workflows.py"

COMPLIANT = """
on: push
defaults:
  run:
    shell: ci-watch -- bash -e {0}
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - run: echo hi
"""


def check(mark, tmp_path, files):
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    for name, body in files.items():
        (workflows / name).write_text(textwrap.dedent(body))
    return subprocess.run(
        [sys.executable, str(CHECKER), str(tmp_path)],
        env=child_env(mark),
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_compliant_workflow_passes(mark, tmp_path):
    result = check(mark, tmp_path, {"ci.yml": COMPLIANT})
    assert result.returncode == 0, result.stderr


def test_job_level_shell_passes(mark, tmp_path):
    body = """
    on: push
    jobs:
      build:
        runs-on: ubuntu-latest
        timeout-minutes: 5
        defaults:
          run:
            shell: ci-watch -- bash -e {0}
        steps:
          - run: echo hi
    """
    assert check(mark, tmp_path, {"ci.yaml": body}).returncode == 0


def test_job_without_run_steps_needs_no_shell(mark, tmp_path):
    body = """
    on: push
    jobs:
      lint:
        runs-on: ubuntu-latest
        timeout-minutes: 5
        steps:
          - uses: actions/checkout@v4
    """
    assert check(mark, tmp_path, {"ci.yml": body}).returncode == 0


def test_reusable_caller_is_allowed_without_shell_or_timeout(mark, tmp_path):
    body = """
    on: push
    jobs:
      call:
        uses: ./.github/workflows/other.yml
    """
    assert check(mark, tmp_path, {"ci.yml": body, "other.yml": COMPLIANT}).returncode == 0


def test_reusable_caller_with_timeout_is_rejected(mark, tmp_path):
    body = """
    on: push
    jobs:
      call:
        uses: ./.github/workflows/other.yml
        timeout-minutes: 5
    """
    result = check(mark, tmp_path, {"ci.yml": body})
    assert result.returncode == 1
    assert "not allowed on a reusable-workflow caller" in result.stderr


def test_missing_ci_watch_shell_is_rejected(mark, tmp_path):
    body = """
    on: push
    jobs:
      build:
        runs-on: ubuntu-latest
        timeout-minutes: 5
        steps:
          - run: echo hi
    """
    result = check(mark, tmp_path, {"ci.yml": body})
    assert result.returncode == 1
    assert "defaults.run.shell must invoke ci-watch" in result.stderr


def test_job_shell_overriding_workflow_shell_is_rejected(mark, tmp_path):
    body = COMPLIANT.replace(
        "    timeout-minutes: 30\n",
        "    timeout-minutes: 30\n    defaults:\n      run:\n        shell: bash\n",
    )
    assert check(mark, tmp_path, {"ci.yml": body}).returncode == 1


def test_step_shell_bypass_is_rejected(mark, tmp_path):
    body = COMPLIANT.replace("      - run: echo hi", "      - run: echo hi\n        shell: bash")
    result = check(mark, tmp_path, {"ci.yml": body})
    assert result.returncode == 1
    assert "must start with ci-watch" in result.stderr


@pytest.mark.parametrize("timeout_line", ["", "timeout-minutes: 0", "timeout-minutes: abc", "timeout-minutes: true", "timeout-minutes: 1.5"])
def test_missing_or_bad_timeout_is_rejected(mark, tmp_path, timeout_line):
    body = COMPLIANT.replace("timeout-minutes: 30", timeout_line)
    result = check(mark, tmp_path, {"ci.yml": body})
    assert result.returncode == 1
    assert "timeout-minutes" in result.stderr


def test_malformed_yaml_fails_closed(mark, tmp_path):
    result = check(mark, tmp_path, {"ci.yml": COMPLIANT, "broken.yml": "jobs: [unclosed\n  - : :\n"})
    assert result.returncode == 1
    assert "broken.yml: malformed YAML" in result.stderr


def test_non_mapping_and_empty_documents_fail_closed(mark, tmp_path):
    result = check(mark, tmp_path, {"list.yml": "- a\n- b\n", "empty.yml": ""})
    assert result.returncode == 1
    assert "list.yml: top level is not a mapping" in result.stderr
    assert "empty.yml: top level is not a mapping" in result.stderr


def test_unreadable_file_fails_closed(mark, tmp_path):
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "binary.yml").write_bytes(b"\xff\xfe\x00bad")
    result = subprocess.run(
        [sys.executable, str(CHECKER), str(tmp_path)], env=child_env(mark), capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "binary.yml" in result.stderr


def test_no_workflows_fails_closed(mark, tmp_path):
    result = subprocess.run(
        [sys.executable, str(CHECKER), str(tmp_path)], env=child_env(mark), capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "no workflow files" in result.stderr


@pytest.mark.parametrize(
    "shell",
    [
        "bash -c 'echo ci-watch'",
        "ci-watch --mode off -- bash -e {0}",
        "ci-watch --mode=off -- bash -e {0}",
        "ci-watch bash -e {0}",
        "ci-watch -- bash -e",
        "ci-watch -- bash -e {0} ; true",
        "echo ci-watch -- bash {0}",
        "ci-watch -- bash -c 'unterminated {0}",
        "",
    ],
)
def test_shell_bypasses_are_rejected(mark, tmp_path, shell):
    body = COMPLIANT.replace("shell: ci-watch -- bash -e {0}", "shell: " + json.dumps(shell))
    result = check(mark, tmp_path, {"ci.yml": body})
    assert result.returncode == 1, result.stdout
    assert "defaults.run.shell must invoke ci-watch" in result.stderr


@pytest.mark.parametrize(
    "shell",
    [
        "ci-watch -- bash --noprofile --norc -eo pipefail {0}",
        "ci-watch --stall 1200 -- bash --noprofile --norc -eo pipefail {0}",
        "/usr/local/bin/ci-watch --mode warn -- bash -e {0}",
    ],
)
def test_legitimate_shells_pass(mark, tmp_path, shell):
    body = COMPLIANT.replace("shell: ci-watch -- bash -e {0}", "shell: " + json.dumps(shell))
    assert check(mark, tmp_path, {"ci.yml": body}).returncode == 0


def test_step_mode_off_is_rejected(mark, tmp_path):
    body = COMPLIANT.replace(
        "      - run: echo hi",
        "      - run: echo hi\n        shell: ci-watch --mode off -- bash {0}",
    )
    result = check(mark, tmp_path, {"ci.yml": body})
    assert result.returncode == 1
    assert "--mode off" in result.stderr


@pytest.mark.parametrize("value", ["${{ vars.CI_TIMEOUT }}", "${{ fromJSON(matrix.minutes) }}"])
def test_timeout_expression_is_accepted(mark, tmp_path, value):
    body = COMPLIANT.replace("timeout-minutes: 30", f"timeout-minutes: {json.dumps(value)}")
    result = check(mark, tmp_path, {"ci.yml": body})
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("value", ["'${{ broken'", "'30'", "'abc ${{ x }}'"])
def test_timeout_non_expression_string_is_rejected(mark, tmp_path, value):
    body = COMPLIANT.replace("timeout-minutes: 30", f"timeout-minutes: {value}")
    assert check(mark, tmp_path, {"ci.yml": body}).returncode == 1
