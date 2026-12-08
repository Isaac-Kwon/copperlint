"""A bounded placement loop for cheaper or local models, driven through the daemon's tool layer.

The model never writes coordinates. Each turn it is shown a short list of enumerated fixes taken from the
lint report and answers with indices (or ``stop``); the harness previews, applies only what improves the score
and rolls back the rest.
"""
