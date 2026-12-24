"""Entry point: parse configuration, then run the monitored command."""

import os
import sys

from . import config, monitor


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        settings = config.parse(arguments, os.environ)
    except config.ConfigError as error:
        sys.stderr.write(f"ci-watch: {error}\n")
        return config.EXIT_CONFIG_ERROR
    return monitor.run(settings)
