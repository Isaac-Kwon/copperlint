"""Puts ``tests/`` on sys.path so helper modules such as ``board_scan`` import by name.

Also registers the Hypothesis profiles. ``gate`` (default) keeps the gate run fast and
reproducible; ``thorough`` runs far more examples for the scheduled CI job. Select with
``HYPOTHESIS_PROFILE=thorough``. Tests must not hard-code ``max_examples``.
"""

import os

from hypothesis import settings

settings.register_profile(
    "gate",
    max_examples=25,
    derandomize=True,
    deadline=None,
    print_blob=True,
)
settings.register_profile(
    "thorough",
    max_examples=500,
    derandomize=False,
    deadline=None,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "gate"))
