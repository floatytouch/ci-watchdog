#!/usr/bin/env python3
"""Fail unless every workflow job is wrapped by ci-watch and has a timeout."""

import os
import re
import shlex
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.stderr.write("check-workflows: PyYAML is required (pip install pyyaml)\n")
    sys.exit(2)

WORKFLOW_GLOBS = ("*.yml", "*.yaml")
WATCH_COMMAND = "ci-watch"
EXPRESSION_PATTERN = re.compile(r"^\$\{\{.*\}\}$", re.DOTALL)
SHELL_PLACEHOLDER = "{0}"
EXIT_VIOLATIONS = 1
EXIT_USAGE = 2


def default_shell(container) -> str:
    if not isinstance(container, dict):
        return ""
    defaults = container.get("defaults")
    run_defaults = defaults.get("run") if isinstance(defaults, dict) else None
    shell = run_defaults.get("shell") if isinstance(run_defaults, dict) else None
    return shell if isinstance(shell, str) else ""


def is_valid_timeout(value) -> bool:
    if isinstance(value, str):
        return EXPRESSION_PATTERN.match(value.strip()) is not None
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def shell_violation(shell: str) -> str:
    """Return why the shell string does not run steps through ci-watch, or ''."""
    if not shell:
        return "is empty"
    try:
        tokens = shlex.split(shell)
    except ValueError as error:
        return f"cannot be parsed ({error})"
    if not tokens or os.path.basename(tokens[0]) != WATCH_COMMAND:
        return f"must start with {WATCH_COMMAND}"
    if "--" not in tokens[1:]:
        return "must pass '--' before the wrapped shell"
    if tokens[-1] != SHELL_PLACEHOLDER:
        return f"must end with {SHELL_PLACEHOLDER}"
    for index, token in enumerate(tokens[1:], start=1):
        if token == "--":
            break
        if token == "--mode=off" or (token == "--mode" and tokens[index + 1 : index + 2] == ["off"]):
            return "must not disable the watchdog with --mode off"
    return ""


def check_reusable_caller(where: str, job: dict) -> list:
    if "timeout-minutes" in job:
        return [f"{where}: timeout-minutes is not allowed on a reusable-workflow caller job"]
    return []


def check_step_shells(where: str, steps: list) -> list:
    problems = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or "run" not in step:
            continue
        shell = step.get("shell")
        if not isinstance(shell, str):
            continue
        reason = shell_violation(shell)
        if reason:
            problems.append(f"{where}: step {index + 1} shell '{shell}' {reason}")
    return problems


def check_job(where: str, job, workflow_shell: str) -> list:
    if not isinstance(job, dict):
        return [f"{where}: job definition is not a mapping"]
    steps = job.get("steps")
    if "uses" in job and steps is None:
        return check_reusable_caller(where, job)
    problems = []
    if not is_valid_timeout(job.get("timeout-minutes")):
        problems.append(
            f"{where}: missing explicit positive integer or ${{{{ expression }}}} timeout-minutes"
        )
    if not isinstance(steps, list):
        return problems + [f"{where}: steps must be a list"]
    if not any(isinstance(step, dict) and "run" in step for step in steps):
        return problems
    effective_shell = default_shell(job) or workflow_shell
    reason = shell_violation(effective_shell)
    if reason:
        problems.append(
            f"{where}: defaults.run.shell must invoke {WATCH_COMMAND} (job or workflow level): {reason}"
        )
    return problems + check_step_shells(where, steps)


def check_document(name: str, document) -> list:
    if not isinstance(document, dict):
        return [f"{name}: top level is not a mapping"]
    jobs = document.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return [f"{name}: jobs must be a non-empty mapping"]
    workflow_shell = default_shell(document)
    problems = []
    for job_id, job in jobs.items():
        problems += check_job(f"{name}: job '{job_id}'", job, workflow_shell)
    return problems


def check_file(path: Path) -> list:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        return [f"{path.name}: unreadable: {error}"]
    except yaml.YAMLError as error:
        return [f"{path.name}: malformed YAML: {error}"]
    return check_document(path.name, document)


def find_workflows(repo_root: Path) -> list:
    directory = repo_root / ".github" / "workflows"
    files = []
    for pattern in WORKFLOW_GLOBS:
        files += directory.glob(pattern)
    return sorted(files)


def main(argv) -> int:
    if len(argv) > 1:
        sys.stderr.write("usage: check-workflows.py [repo-root]\n")
        return EXIT_USAGE
    repo_root = Path(argv[0] if argv else ".")
    files = find_workflows(repo_root)
    if not files:
        sys.stderr.write(f"check-workflows: no workflow files under {repo_root}/.github/workflows\n")
        return EXIT_USAGE
    problems = []
    for path in files:
        problems += check_file(path)
    for problem in problems:
        sys.stderr.write(f"VIOLATION {problem}\n")
    if problems:
        return EXIT_VIOLATIONS
    print(f"check-workflows: {len(files)} workflow file(s) compliant")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
