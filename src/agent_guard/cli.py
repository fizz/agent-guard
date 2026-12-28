"""A stdin/stdout CLI so every harness adapter can stay tiny."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from .policy import RULES, evaluate
from .protocol import Request


def _load_request(stream: Any) -> Request:
    try:
        value = json.load(stream)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid request JSON: {error.msg}") from error
    if not isinstance(value, dict):
        raise ValueError("request JSON must be an object")
    return Request.from_dict(value)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-guard")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="evaluate one normalized request from stdin")
    commands.add_parser("rules", help="list installed policy rule names")
    args = parser.parse_args(argv)

    if args.command == "rules":
        for name in RULES:
            print(name)
        return 0

    try:
        result = evaluate(_load_request(sys.stdin))
    except ValueError as error:
        print(f"agent-guard: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        # Exit 1 means "deny", so a defect must not end with Python's own exit code 1.
        print(f"agent-guard: internal error: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result.to_dict(), sort_keys=True))
    return 0 if result.decision.value != "deny" else 1


if __name__ == "__main__":
    raise SystemExit(main())
