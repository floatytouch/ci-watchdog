import pytest

from ci_watchdog import config
from support import run_watch


def parse(args, env=None):
    return config.parse(args, env or {})


def test_defaults():
    settings = parse(["--", "true"])
    assert settings.stall_seconds == config.DEFAULT_STALL_SECONDS
    assert settings.grace_seconds == config.DEFAULT_GRACE_SECONDS
    assert settings.poll_seconds == config.DEFAULT_POLL_SECONDS
    assert settings.mode == "kill"
    assert settings.command == ("true",)


def test_env_fallback_and_cli_override():
    env = {"CI_WATCHDOG_STALL_SECONDS": "300", "CI_WATCHDOG_MODE": "warn", "CI_WATCHDOG_GRACE_SECONDS": "7"}
    from_env = parse(["--", "true"], env)
    assert (from_env.stall_seconds, from_env.mode, from_env.grace_seconds) == (300, "warn", 7)
    from_cli = parse(["--stall", "10", "--mode", "off", "--grace", "1", "--", "true"], env)
    assert (from_cli.stall_seconds, from_cli.mode, from_cli.grace_seconds) == (10, "off", 1)


def test_diag_dir_from_runner_temp():
    settings = parse(["--", "true"], {"RUNNER_TEMP": "/runner/tmp"})
    assert settings.diag_dir == "/runner/tmp/ci-watchdog"


@pytest.mark.parametrize(
    "args,env",
    [
        (["--mode", "bogus", "--", "true"], {}),
        (["--stall", "0", "--", "true"], {}),
        (["--stall", "-5", "--", "true"], {}),
        (["--stall", "9999", "--", "true"], {}),
        (["--stall", "abc", "--", "true"], {}),
        (["--stall", "nan", "--", "true"], {}),
        (["--grace", "-1", "--", "true"], {}),
        (["--poll", "0", "--", "true"], {}),
        (["--", ], {}),
        (["--stall", "5"], {}),
        (["--unknown", "--", "true"], {}),
        (["--", "true"], {"CI_WATCHDOG_MODE": "bogus"}),
        (["--", "true"], {"CI_WATCHDOG_STALL_SECONDS": "9999"}),
    ],
)
def test_invalid_input_raises(args, env):
    with pytest.raises(config.ConfigError):
        parse(args, env)


def test_allow_extended():
    assert parse(["--stall", "9999", "--allow-extended", "--", "true"]).stall_seconds == 9999


@pytest.mark.parametrize(
    "args,env",
    [
        (["--mode", "bogus", "--", "true"], {}),
        (["--stall", "0", "--", "true"], {}),
        (["--stall", "9999", "--", "true"], {}),
        (["--stall", "5"], {}),
    ],
)
def test_cli_exits_two(mark, args, env):
    result = run_watch(mark, args, **env)
    assert result.returncode == config.EXIT_CONFIG_ERROR
    assert result.stderr.startswith("ci-watch:")


def test_cli_exits_two_on_invalid_env_mode(mark):
    result = run_watch(mark, ["--", "true"], CI_WATCHDOG_MODE="bogus")
    assert result.returncode == config.EXIT_CONFIG_ERROR
