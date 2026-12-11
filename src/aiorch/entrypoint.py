"""Fast CLI entrypoint dispatching `hook-event` and `run` before importing heavy CLI deps."""

from __future__ import annotations

import sys


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "hook-event":
        from aiorch.hooks import run_hook_cli

        raise SystemExit(run_hook_cli(sys.argv[2:]))

    if len(sys.argv) >= 2 and sys.argv[1] == "run":
        from aiorch.compress.shell_runner import run_shell_cli

        raise SystemExit(run_shell_cli(sys.argv[2:]))

    from aiorch.cli import app

    app()


if __name__ == "__main__":
    main()
