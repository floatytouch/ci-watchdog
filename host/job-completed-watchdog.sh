#!/usr/bin/env bash
# Prints and clears stall reports left by runner-stall-watch.py.
# Use as ACTIONS_RUNNER_HOOK_JOB_COMPLETED, or source it and call report_runner_stalls.

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
fi

readonly WATCHDOG_DIR_NAME="_watchdog"
readonly MODE_LINE_PREFIX="host-watchdog-mode: "
readonly FENCE_TOKEN_BYTES=16

_escape_annotation() {
  local text="$1"
  text="${text//'%'/'%25'}"
  text="${text//$'\r'/'%0D'}"
  text="${text//$'\n'/'%0A'}"
  printf '%s' "$text"
}

_fence_token() {
  od -An -N"$FENCE_TOKEN_BYTES" -tx1 /dev/urandom | tr -d ' \n'
}

_print_fenced() {
  local file="$1" token
  token="$(_fence_token)"
  echo "::stop-commands::${token}"
  cat "$file"
  echo "::${token}::"
}

_report_mode() {
  local first_line
  # read fails on a file without a trailing newline but still fills the variable
  IFS= read -r first_line < "$1" || true
  if [[ "$first_line" == "${MODE_LINE_PREFIX}"* ]]; then
    echo "${first_line#"$MODE_LINE_PREFIX"}"
  else
    echo "unknown"
  fi
}

_report_headline() {
  local mode="$1" name="$2"
  case "$mode" in
    kill) echo "host watchdog killed a stalled step (report: ${name})" ;;
    *) echo "host watchdog flagged a stalled step (report: ${name})" ;;
  esac
}

report_runner_stalls() {
  local runner_root="${1:-${RUNNER_ROOT:-}}"
  if [[ -z "$runner_root" && -n "${RUNNER_TEMP:-}" ]]; then
    runner_root="$(dirname "$(dirname "$RUNNER_TEMP")")"
  fi
  if [[ -z "$runner_root" || "$runner_root" != /* ]]; then
    echo "job-completed-watchdog: runner root (argument, RUNNER_ROOT or RUNNER_TEMP) must resolve to an absolute path, got '${runner_root}'" >&2
    return 2
  fi
  local watchdog_dir="$runner_root/$WATCHDOG_DIR_NAME"
  if [[ ! -d "$watchdog_dir" ]]; then
    echo "job-completed-watchdog: WARNING no $WATCHDOG_DIR_NAME directory under $runner_root; nothing to report (is runner-stall-watch.py watching this runner?)" >&2
    return 0
  fi
  local report mode
  for report in "$watchdog_dir"/*.txt; do
    [[ -e "$report" ]] || continue
    mode="$(_report_mode "$report")"
    echo "::error title=CI runner watchdog::$(_escape_annotation "$(_report_headline "$mode" "${report##*/}")")"
    _print_fenced "$report"
    rm -f -- "$report"
  done
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  report_runner_stalls "$@"
fi
