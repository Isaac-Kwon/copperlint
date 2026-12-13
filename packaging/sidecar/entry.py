"""Entry point of the frozen ``copperlint`` executable."""

import multiprocessing

from copperlint.cli import main

multiprocessing.freeze_support()
raise SystemExit(main())
