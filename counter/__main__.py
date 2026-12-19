"""Run the counter HTTP service with ``python -m counter``."""

import sys

from .env import EnvError, load
from .server import serve


def main():
    try:
        config = load()
    except EnvError as exc:
        # In particular, reject factory/registration secrets before opening a
        # socket or printing the listener banner.
        print("counter configuration error: %s" % exc, file=sys.stderr)
        return 2
    try:
        serve(config)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print("counter startup error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
