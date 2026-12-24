# ci-watchdog

A no-progress watchdog for CI. `ci-watch` runs a command, streams its output, and
kills the whole process tree when neither stdout nor stderr produced a byte for
20 minutes (default). Python 3 standard library only; Linux and macOS.

Two layers:

- **Layer B, `ci-watch`** wraps each step through `defaults.run.shell`.
- **Layer A, `host/`** is a backstop daemon for self-hosted runners that kills a step
  the wrapper could not (for example when the wrapper itself is not installed).

## ci-watch

```
ci-watch [--stall S] [--grace S] [--poll S] [--mode kill|warn|off]
         [--diag-dir DIR] [--allow-extended] -- command [args...]
```

| Setting | Flag | Environment | Default |
| --- | --- | --- | --- |
| Stall limit | `--stall` | `CI_WATCHDOG_STALL_SECONDS` | 1200 (max 1800 unless `--allow-extended`) |
| Mode | `--mode` | `CI_WATCHDOG_MODE` | `kill` |
| SIGTERM to SIGKILL grace | `--grace` | `CI_WATCHDOG_GRACE_SECONDS` | 30 |
| Idle check interval | `--poll` | | 1.0 |

Flags override the environment. Invalid input exits 2.

- `kill`: on stall prints `::error title=CI watchdog::...`, a process tree and JVM
  thread dumps, writes `$RUNNER_TEMP/ci-watchdog/stall-<pid>-<ts>.txt` (or `--diag-dir`),
  kills the tree (including children that called `setsid`) and exits 124.
- `warn`: prints `::warning` plus diagnostics and keeps running.
- `off`: runs the command unchanged. This is the emergency rollback.

Exit codes: the child's own code, 124 stall, 2 bad configuration, 126/127 cannot run,
`128 + n` after signal `n` (the child tree is reaped first). A normal exit does not
kill intentionally detached background services.

## Adopt it

Self-hosted runner: make `bin/ci-watch` available on the runner's `PATH`
(for example symlink it into `/usr/local/bin`), then in the workflow:

```yaml
defaults:
  run:
    shell: ci-watch -- bash --noprofile --norc -eo pipefail {0}
```

GitHub-hosted runner: add the setup action first. Pin it by full commit SHA, not a
movable tag (`uses: floatytouch/ci-watchdog/setup@<40-char-sha> # v1`), because the
action runs with your job's permissions. It puts `ci-watch` on `PATH`,
exports the mode and stall settings, and installs the Gradle heartbeat script.

```yaml
steps:
  - uses: floatytouch/ci-watchdog/setup@v1
    with:
      mode: kill            # kill | warn | off
      stall-seconds: "1200" # 1 to 1800
      install-gradle-init: "true"
```

See `templates/ci-watchdog-snippet.yml` for a complete job.

### Silent tools need a heartbeat

The watchdog only sees output, so make long quiet tools talk:

- Gradle: `--console=plain --no-daemon`. A daemon outlives the step, keeps its own
  output channel and can look alive to the watchdog; `--no-daemon` keeps the build in
  the process tree that gets reaped. The setup action installs `gradle/ci-progress.init.gradle`,
  which prints a progress line at most every 60 seconds (`CI_WATCHDOG_GRADLE_INTERVAL_SECONDS`
  to change) and every failed test immediately. It does nothing unless
  `GITHUB_ACTIONS=true` and `CI_WATCHDOG_PROGRESS=1`.
- Flutter: `flutter test --reporter expanded`
- pytest: `pytest -v`
- Node: `npm test -- --verbose` (or your runner's verbose reporter)

### Emergency rollback

Set `CI_WATCHDOG_MODE=off` in the workflow `env:` or as a repository variable
mapped to it. No code change is needed. This disables Layer B only: the Layer A host
daemon keeps watching the runner's job log and will still kill a step that stays silent
longer than its own `--stall` (default 1500s). To stop Layer A as well, stop the daemon
or run it with `--mode warn`.

A stall limit above 1800 seconds is refused unless `--allow-extended` is passed; use it
only for steps that are known to be silent for longer, and keep Layer A's `--stall`
above the same value or it will kill the step first.

### macOS

Process discovery uses `ps -E -ax`, which appends each process's environment so
children that called `setsid` are found by their `CI_WATCHDOG_TOKEN`. macOS only
reveals the environment of processes owned by the same user (and hides it when
SIP restricts the target), so an escapee running as another user or under a
SIP-protected binary is not found; process-group members are always reaped. If `ps`
itself fails or takes over 5 seconds, `ci-watch` falls back to the process group.
The Layer A host daemon reads `/proc` and is Linux-only.

## Layer A: host backstop for self-hosted runners

```
host/runner-stall-watch.py --runner-root /path/to/runner [--runner-root ...] \
    [--stall 1500] [--poll 15] [--grace 30] [--mode kill|warn] [--once]
```

It finds each `Runner.Worker` that belongs to a watched runner directory, and when
the newest `_diag/pages/*.log` (else `_diag/Worker_*.log`) is older than `--stall` it
writes `<runner>/_watchdog/stall-<worker pid>.txt` and, in `kill` mode, terminates only
the step's processes (children plus anything sharing its `RUNNER_TRACKING_ID`). The
worker and listener stay alive so GitHub fails the step and still runs `if: always()`
cleanup. Run it under any supervisor (systemd, supervisord, a sidecar container).

Set `ACTIONS_RUNNER_HOOK_JOB_COMPLETED` to `host/job-completed-watchdog.sh` (or source it
and call `report_runner_stalls <runner-root>`). It prints a `::error title=CI runner watchdog::`
annotation (worded "killed" or "flagged" according to the daemon's `--mode`) with the dump
into the job log, fenced in `::stop-commands::` so output from a stalled step cannot
inject workflow commands, and deletes the report. If `<root>/_watchdog` does not exist
it logs a warning to stderr and exits 0. The root defaults to
`RUNNER_ROOT`, else two levels above `RUNNER_TEMP`.

## Workflow linter

```
python3 scripts/check-workflows.py [repo-root]
```

Requires PyYAML. Fails (exit 1) unless every job has a positive integer (or a
`${{ ... }}` expression) `timeout-minutes` and every job with `run:` steps has an
effective `defaults.run.shell` (and any step `shell:`) that parses with shell quoting
rules, starts with `ci-watch`, contains `--`, ends with `{0}` and does not use
`--mode off`. Reusable-workflow caller
jobs (`uses:`) are exempt from the shell rule and must not set `timeout-minutes`.
Unreadable or malformed files, or no workflow files at all, also fail.

## Tests

```
pytest -v
```

Every test counts leftover processes before and after. The JVM test needs `javac`,
`java` and `jcmd`. CI runs the suite and the linter on ubuntu-latest and macos-latest.
