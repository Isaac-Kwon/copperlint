"""Probe: discover several KiCad instances through their sockets on Linux. Run in the box.

Globs ``api*.sock`` in /tmp/kicad (and the flatpak cache dir), pings each with kipy and prints version,
open board and the pid from the file name. Also tries a wrong token against every socket.
"""

import glob
import json
import os
import re
import time

from kipy import KiCad
from kipy.proto.common.types import DocumentType

DIRS = ["/tmp/kicad", os.path.expanduser("~/.var/app/org.kicad.KiCad/cache/tmp/kicad")]


def main() -> None:
    out = []
    for d in DIRS:
        for path in sorted(glob.glob(os.path.join(d, "api*.sock"))):
            m = re.search(r"api-(\d+)\.sock$", path)
            rec: dict = {"socket": path, "pid_in_name": int(m.group(1)) if m else None}
            t = time.perf_counter()
            try:
                k = KiCad(socket_path="ipc://" + path, timeout_ms=2000)
                k.ping()
                rec["version"] = str(k.get_version())
                rec["boards"] = [x.board_filename for x in k.get_open_documents(DocumentType.DOCTYPE_PCB)]
                rec["project"] = k.get_open_documents(DocumentType.DOCTYPE_PCB)[0].project.path
            except Exception as e:  # noqa: BLE001
                rec["error"] = f"{type(e).__name__}: {e}"
            rec["ms"] = round((time.perf_counter() - t) * 1000, 1)
            try:
                KiCad(socket_path="ipc://" + path, kicad_token="wrong", timeout_ms=2000).get_version()
                rec["wrong_token"] = "accepted"
            except Exception as e:  # noqa: BLE001
                rec["wrong_token"] = f"{type(e).__name__}: {e}"
            out.append(rec)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
