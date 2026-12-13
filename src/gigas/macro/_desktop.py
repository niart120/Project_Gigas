"""Own a non-interactive station separately from the Qt process."""

import sys

from gigas.macro._windows import isolated_desktop

if __name__ == "__main__":
    with isolated_desktop(bytes.fromhex(sys.argv[1])) as desktop:
        sys.stdout.write(desktop + "\n")
        sys.stdout.flush()
        sys.stdin.buffer.read(1)
