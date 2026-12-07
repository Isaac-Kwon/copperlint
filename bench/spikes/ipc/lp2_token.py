"""Probe: does an external client need KICAD_API_TOKEN? Connects with an empty, a wrong and no token.

    python lp2_token.py [SOCKET_URL]

Uses kipy's default socket URL when none is given (works on Windows and Linux).
"""

import json
import sys
import time

from kipy import KiCad


def attempt(label: str, url: str | None, token: str | None) -> dict:
    out: dict = {"case": label}
    t = time.perf_counter()
    try:
        k = KiCad(socket_path=url, kicad_token=token, timeout_ms=3000)
        out["version"] = str(k.get_version())
        board = k.get_board()
        out["footprints"] = len(board.get_footprints())
        out["ok"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    out["ms"] = round((time.perf_counter() - t) * 1000, 1)
    return out


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else None
    print(
        json.dumps(
            [
                attempt("default (empty token)", url, None),
                attempt("wrong token", url, "not-the-token"),
            ],
            indent=1,
        )
    )
