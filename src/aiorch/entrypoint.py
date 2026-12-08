"""Fast CLI entrypoint dispatching `hook-event` before importing heavy CLI deps."""

from __future__ import annotations

import sys


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "hook-event":
        from aiorch.hooks import run_hook_cli

        raise SystemExit(run_hook_cli(sys.argv[2:]))

    from aiorch.cli import app

    app()


if __name__ == "__main__":
    main()
