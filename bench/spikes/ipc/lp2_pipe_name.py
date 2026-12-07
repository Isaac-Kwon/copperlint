r"""Probe: how nng maps kipy's default Windows socket URL to a named pipe (no KiCad needed).

Listens with pynng on the same URL kipy builds (``ipc://<tempdir>\kicad\api.sock``) and lists the
entries of ``\\.\pipe\`` before and after. Windows only.
"""

import os
import sys
from tempfile import gettempdir

import pynng

PIPE_DIR = "\\\\.\\pipe\\"


def pipes() -> set[str]:
    return set(os.listdir(PIPE_DIR))


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else f"ipc://{gettempdir()}\\kicad\\api-probe.sock"
    before = pipes()
    with pynng.Rep0(listen=url):
        after = pipes()
        print("url:", url)
        print("new pipes:", sorted(after - before))


if __name__ == "__main__":
    main()
