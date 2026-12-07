r"""Probe: discover KiCad IPC endpoints on Windows (named pipes) and ping each one with kipy.

Lists the entries of ``\\.\pipe\`` whose name contains ``kicad`` (nng maps ``ipc://<path>`` to the pipe
``\\.\pipe\<path>``), then connects to every candidate and prints version and open board. Windows only.
"""

import json
import os
import time

from kipy import KiCad
from kipy.proto.common.types import DocumentType

PIPE_DIR = "\\\\.\\pipe\\"


def candidates() -> list[str]:
    return sorted(p for p in os.listdir(PIPE_DIR) if "kicad" in p.lower())


def probe(pipe_name: str) -> dict:
    url = "ipc://" + pipe_name
    t = time.perf_counter()
    out: dict = {"pipe": pipe_name, "url": url}
    try:
        k = KiCad(socket_path=url, timeout_ms=2000)
        k.ping()
        out["version"] = str(k.get_version())
        docs = k.get_open_documents(DocumentType.DOCTYPE_PCB)
        out["documents"] = [d.board_filename for d in docs]
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    out["ms"] = round((time.perf_counter() - t) * 1000, 1)
    return out


if __name__ == "__main__":
    print(json.dumps([probe(p) for p in candidates()], indent=1))
