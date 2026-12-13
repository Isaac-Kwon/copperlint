"""Entry point of the frozen ``copperlint`` executable."""

import multiprocessing
import sys

# copperlint starts its document text extractor as ``[sys.executable, "-I", "-m", <module>, FILE]``, with
# ``-X utf8`` before it in one place. In the frozen program ``sys.executable`` is this file, so it has to
# accept that command line. Only this one module can be run; it is not a general Python runner.
EXTRACTOR = ["-I", "-m", "copperlint.io.doc_extract"]


def run() -> int:
    args = sys.argv[1:]
    if args[:2] == ["-X", "utf8"]:
        args = args[2:]
    if args[:3] == EXTRACTOR:
        # its output is UTF-8 or plain ASCII whatever the console code page is
        from copperlint.io import doc_extract

        return doc_extract.main(["doc_extract", *args[3:]])
    from copperlint.cli import main

    return main()


multiprocessing.freeze_support()
raise SystemExit(run())
