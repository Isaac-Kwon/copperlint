"""The shared error code table: a refusal must map to its own status, never the 500 fallback."""

from __future__ import annotations

from copperlint.daemon.errors import CODES, ServiceError


def test_would_raise_hard_is_a_conflict_refusal_not_a_server_error() -> None:
    assert "would_raise_hard" in CODES
    err = ServiceError("would_raise_hard", "these actions would raise the HARD count; nothing was applied")
    assert err.http_status == 409
    assert err.retryable is False
    assert err.to_dict()["error"]["code"] == "would_raise_hard"
