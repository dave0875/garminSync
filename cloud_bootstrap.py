"""Compatibility entrypoint for explicit local account enrollment.

The earlier unbound bootstrap is superseded by cloud_auth.enroll_interactive;
both entrypoints now enforce the same private, locked account binding.
"""
import argparse
import os
from pathlib import Path
import sys

from cloud_auth import enroll_interactive
from cloud_pilot_install import runtime_admission


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("token_dir", type=Path)
    parser.add_argument("--reauthenticate", action="store_true")
    args = parser.parse_args(argv)
    if any(name in os.environ for name in ("CI", "GITHUB_ACTIONS", "RUNNER_NAME")):
        return 2
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        return 2
    try:
        runtime_admission()
        if args.token_dir != Path.home() / ".local/state/garmin-wireless/tokens":
            raise PermissionError("live enrollment requires the installed private state root")
        enroll_interactive(args.token_dir, reauthenticate=args.reauthenticate)
    except Exception:
        print("Enrollment incomplete; use a private local terminal.", file=sys.stderr)
        return 1
    print("Private account enrollment complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
