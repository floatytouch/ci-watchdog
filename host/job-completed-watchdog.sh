#!/usr/bin/env bash
# Prints and clears stall reports left by runner-stall-watch.py.
# Use as ACTIONS_RUNNER_HOOK_JOB_COMPLETED, or source it and call report_runner_stalls.
set -euo pipefail

report_runner_stalls() {
  local runner_root="${1:-${RUNNER_ROOT:-}}"
  if [[ -z "$runner_root" && -n "${RUNNER_TEMP:-}" ]]; then
    runner_root="$(dirname "$(dirname "$RUNNER_TEMP")")"
  fi
  if [[ -z "$runner_root" || "$runner_root" != /* ]]; then
    echo "job-completed-watchdog: runner root (argument, RUNNER_ROOT or RUNNER_TEMP) must resolve to an absolute path, got '${runner_root}'" >&2
    return 2
  fi
  local report
  for report in "$runner_root"/_watchdog/*.txt; do
    [[ -e "$report" ]] || continue
    echo "::error title=CI runner watchdog::host watchdog killed a stalled step (report: ${report##*/})"
    cat "$report"
    rm -f -- "$report"
  done
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  report_runner_stalls "$@"
fi
