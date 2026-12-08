"""Routability oracle: an evaluator the placer does not optimise.

* ``dsn``: Specctra DSN text from the board model (pure) and a guarded file writer.
* ``rudy``: net-bounding-box congestion estimate (pure, integer arithmetic).
* ``ses``: parse a Specctra session (routed result) and measure completion, vias and length.
* ``freerouting``: optional external autorouter run (bench only).
* ``netclasses``: net-class widths and clearances from a ``.kicad_pro`` file.
"""
