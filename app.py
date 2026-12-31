from __future__ import annotations

import argparse
import sys

from offline_cpp_agent.config import default_data_root
from offline_cpp_agent.startup import StartupGuard


def _data_root_from_argv(argv: list[str]) -> str | None:
    for index, item in enumerate(argv):
        if item == "--data-root" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith("--data-root="):
            return item.split("=", 1)[1]
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="CppEvoDesk")
    parser.add_argument("--cli", action="store_true", help="use command-line mode")
    args, remainder = parser.parse_known_args()

    guard = StartupGuard(_data_root_from_argv(sys.argv[1:]) or default_data_root())
    guard.check()
    delegated = guard.delegate_to_active(sys.argv[1:])
    if delegated is not None:
        return delegated

    if args.cli:
        from offline_cpp_agent.cli import main as cli_main
        return cli_main(remainder)
    from offline_cpp_agent.gui import main as gui_main
    gui_main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
