"""Application composition and lifetime management."""

import argparse
import sys

from gigas import __version__
from gigas.diagnostics import redactor


def main() -> int:
    """Run the desktop application and return its process exit code.

    Command-line options are handled before importing Qt.

    Returns:
        Zero after normal shutdown, or one after a handled startup failure.

    Raises:
        SystemExit: For help, version information, or invalid arguments.
    """
    parser = argparse.ArgumentParser(
        prog="gigas",
        description="Run gigas without arguments to open the desktop app.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args()

    try:
        from gigas.app.bootstrap import run  # noqa: PLC0415 -- keep imports free of Qt initialization

        return run()
    except Exception as error:  # noqa: BLE001 -- process entry boundary
        if sys.stderr is not None:
            sys.stderr.write(redactor.clean(f"GIGAS: {type(error).__name__}: {error}\n"))
        return 1
