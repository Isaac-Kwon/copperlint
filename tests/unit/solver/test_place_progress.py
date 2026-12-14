"""The CLI's progress line while the placer runs."""

import threading

from copperlint.cli import _Progress  # pyright: ignore[reportPrivateUsage]


class _Run:
    def progress(self) -> dict[str, object]:
        return {"stage": "polish", "stage_index": 5, "stages": 5, "candidates_used": 1200}


def test_progress_lines_until_closed() -> None:
    seen: list[str] = []
    twice = threading.Event()

    def write(line: str) -> None:
        seen.append(line)
        if len(seen) >= 2:
            twice.set()

    report = _Progress(0.01, write)
    report.watch(_Run())  # pyright: ignore[reportArgumentType]
    assert twice.wait(5)
    assert report.line().startswith("place: polish (5/5), 1200 candidates, ")
    report.close()
    n = len(seen)
    assert report.thread is not None and not report.thread.is_alive()
    assert len(seen) == n


def test_progress_off() -> None:
    report = _Progress(0)
    assert report.thread is None
    assert report.line().startswith("place: preparing, ")
    report.close()
