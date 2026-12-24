"""Command-line and environment configuration for ci-watch."""

import argparse
import os
from dataclasses import dataclass
from typing import Mapping, Sequence

DEFAULT_STALL_SECONDS = 1200
MAX_STALL_SECONDS = 1800
DEFAULT_GRACE_SECONDS = 30
DEFAULT_POLL_SECONDS = 1.0
EXIT_STALL = 124
EXIT_CONFIG_ERROR = 2
VALID_MODES = ("kill", "warn", "off")
DEFAULT_MODE = "kill"

ENV_STALL = "CI_WATCHDOG_STALL_SECONDS"
ENV_MODE = "CI_WATCHDOG_MODE"
ENV_GRACE = "CI_WATCHDOG_GRACE_SECONDS"
ENV_RUNNER_TEMP = "RUNNER_TEMP"

COMMAND_SEPARATOR = "--"


class ConfigError(Exception):
    """Raised when flags or environment values are invalid."""


@dataclass(frozen=True)
class Config:
    stall_seconds: float
    grace_seconds: float
    poll_seconds: float
    mode: str
    diag_dir: str
    command: tuple


def _number(raw: str, source: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{source} must be a number, got {raw!r}") from None
    if value != value or value in (float("inf"), float("-inf")):
        raise ConfigError(f"{source} must be finite, got {raw!r}")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ci-watch",
        description="Run a command and kill it when it prints nothing for too long.",
        usage="ci-watch [options] -- command [args...]",
        allow_abbrev=False,
    )
    parser.add_argument("--stall", help="seconds without output before a stall")
    parser.add_argument("--grace", help="seconds between SIGTERM and SIGKILL")
    parser.add_argument("--poll", help="seconds between idle checks")
    parser.add_argument("--mode", help="kill, warn or off")
    parser.add_argument("--diag-dir", help="directory for stall diagnostics")
    parser.add_argument(
        "--allow-extended",
        action="store_true",
        help=f"allow --stall above {MAX_STALL_SECONDS}",
    )
    return parser


def _split_command(argv: Sequence[str]):
    if COMMAND_SEPARATOR not in argv:
        raise ConfigError("missing '--' before the command to run")
    index = list(argv).index(COMMAND_SEPARATOR)
    return list(argv[:index]), tuple(argv[index + 1 :])


def _parse_flags(flag_args: Sequence[str]) -> argparse.Namespace:
    parser = _build_parser()
    parser.error = _raise_parser_error  # type: ignore[method-assign]
    return parser.parse_args(flag_args)


def _raise_parser_error(message: str):
    raise ConfigError(message)


def _resolve_mode(args, env) -> str:
    mode = args.mode if args.mode is not None else env.get(ENV_MODE) or DEFAULT_MODE
    if mode not in VALID_MODES:
        raise ConfigError(f"mode must be one of {', '.join(VALID_MODES)}, got {mode!r}")
    return mode


def _resolve_stall(args, env) -> float:
    if args.stall is not None:
        stall = _number(args.stall, "--stall")
    elif env.get(ENV_STALL):
        stall = _number(env[ENV_STALL], ENV_STALL)
    else:
        stall = float(DEFAULT_STALL_SECONDS)
    if stall <= 0:
        raise ConfigError(f"stall must be greater than 0, got {stall:g}")
    if stall > MAX_STALL_SECONDS and not args.allow_extended:
        raise ConfigError(
            f"stall {stall:g}s exceeds the {MAX_STALL_SECONDS}s limit; "
            "pass --allow-extended to override"
        )
    return stall


def _resolve_grace(args, env) -> float:
    if args.grace is not None:
        grace = _number(args.grace, "--grace")
    elif env.get(ENV_GRACE):
        grace = _number(env[ENV_GRACE], ENV_GRACE)
    else:
        grace = float(DEFAULT_GRACE_SECONDS)
    if grace < 0:
        raise ConfigError(f"grace must be 0 or more, got {grace:g}")
    return grace


def _resolve_poll(args) -> float:
    poll = _number(args.poll, "--poll") if args.poll is not None else DEFAULT_POLL_SECONDS
    if poll <= 0:
        raise ConfigError(f"poll must be greater than 0, got {poll:g}")
    return poll


def _resolve_diag_dir(args, env) -> str:
    if args.diag_dir:
        return args.diag_dir
    runner_temp = env.get(ENV_RUNNER_TEMP)
    if runner_temp:
        return os.path.join(runner_temp, "ci-watchdog")
    return ""


def parse(argv: Sequence[str], env: Mapping[str, str]) -> Config:
    flag_args, command = _split_command(argv)
    if not command:
        raise ConfigError("no command given after '--'")
    args = _parse_flags(flag_args)
    return Config(
        stall_seconds=_resolve_stall(args, env),
        grace_seconds=_resolve_grace(args, env),
        poll_seconds=_resolve_poll(args),
        mode=_resolve_mode(args, env),
        diag_dir=_resolve_diag_dir(args, env),
        command=command,
    )
