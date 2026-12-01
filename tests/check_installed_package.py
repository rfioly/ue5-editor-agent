"""Assert the installed wheel actually carries every module the code needs.

Run this from a directory that is NOT the checkout, using the interpreter of a
venv that installed the built wheel. It is the only check in this repo that
looks at what a `pip install` user actually gets, and it exists because 0.2.0
shipped without `ue5_remote.py` while 151 tests stayed green: the test runner
puts the repo root on `sys.path`, so the missing file was invisible from
inside the working tree.

    python tests/check_installed_package.py

Exit code 0 means: imports resolve from site-packages, not from the working
tree, and the two version numbers agree.
"""

from __future__ import annotations

import pathlib
import sys


def main() -> int:
    import ue5_agent
    import ue5_agent.backends  # noqa: F401
    import ue5_agent.mcp_server  # noqa: F401
    import ue5_remote
    from ue5_agent.mcp_server import SERVER_VERSION

    problems = []
    for mod in (ue5_agent, ue5_remote):
        where = pathlib.Path(mod.__file__).resolve()
        # Anything under the checkout means the import came from the working
        # tree and this check is proving nothing about the wheel.
        if "site-packages" not in where.parts:
            problems.append(f"{mod.__name__} resolved to {where}, not site-packages")

    if SERVER_VERSION != ue5_agent.__version__:
        problems.append(
            f"mcp_server.SERVER_VERSION is {SERVER_VERSION!r} but "
            f"ue5_agent.__version__ is {ue5_agent.__version__!r}"
        )

    print("ue5_agent   ", ue5_agent.__version__, "->", ue5_agent.__file__)
    print("ue5_remote  ", "->", ue5_remote.__file__)
    print("SERVER_VERSION", repr(SERVER_VERSION))

    if problems:
        for line in problems:
            print("FAIL:", line, file=sys.stderr)
        return 1
    print("installed package looks complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
