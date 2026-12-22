"""One error type for the service layer, the UI API and the MCP tools, with the shared code table."""

from __future__ import annotations

from typing import Any

# code -> (retryable, http status)
CODES: dict[str, tuple[bool, int]] = {
    "invalid_arguments": (False, 400),
    "no_session": (False, 404),
    "session_required": (False, 400),
    "unknown_session": (False, 404),
    "unknown_component": (False, 400),
    "ambiguous_ref": (False, 400),
    "unknown_violation": (False, 404),
    "stale_state": (False, 409),
    "board_changed": (False, 409),
    "not_connected": (True, 503),
    "kicad_busy": (True, 503),
    "board_copy_failed": (True, 503),
    "paused": (True, 423),
    "escalated": (True, 423),
    "locked": (False, 409),
    "held": (False, 409),
    "flip_unsupported": (False, 409),
    "layer_not_enabled": (False, 409),
    "layer_not_allowed": (False, 409),
    "overlay_layer_not_set": (False, 409),
    "item_mismatch": (False, 409),
    "bad_transform": (False, 400),
    "bad_shape": (False, 400),
    "no_transaction": (False, 409),
    "no_pending_bulk_change": (False, 409),
    "transaction_open": (False, 409),
    "pending_commit": (True, 409),
    "limit_reached": (False, 429),
    "revert_detected": (False, 409),
    "budget_exhausted": (False, 429),
    "rate_limited": (True, 429),
    "cursor_invalid": (False, 400),
    "cursor_expired": (True, 410),
    "read_only": (False, 409),
    "unavailable": (False, 503),
    "documents_not_allowed": (False, 403),
    "unknown_document": (False, 404),
    "intent_refused": (False, 409),
    "would_raise_hard": (False, 409),
    "stale_intent": (False, 409),
    "no_intent": (False, 409),
    "bad_path": (False, 400),
    "unsafe_path": (False, 400),
    "not_implemented": (False, 501),
    "shutting_down": (True, 503),
    "provider_error": (True, 502),
    "chat_busy": (True, 409),
    "daemon_busy": (True, 409),
    "unknown_chat": (False, 404),
    "not_in_profile": (False, 403),
    "internal": (False, 500),
    # transport level, only produced by the HTTP server
    "bad_request": (False, 400),
    "unauthorized": (False, 401),
    "forbidden": (False, 403),
    "not_found": (False, 404),
    "method_not_allowed": (False, 405),
    "not_acceptable": (False, 406),
    "payload_too_large": (False, 413),
    "unsupported_media_type": (False, 415),
    "bad_host": (False, 421),
    "too_many_streams": (True, 503),
    # staged assembly (contract copperlint/assembly@0)
    "no_plan": (False, 404),
    "invalid_plan": (False, 400),
    "stale_plan": (False, 409),
    "plan_exists": (False, 409),
    "plan_board_mismatch": (False, 409),
    "forbidden_review": (False, 403),
    "person_cluster": (False, 409),
    "unknown_cluster": (False, 404),
    "stale_step": (False, 409),
    "invalid_answer": (False, 400),
    "assembly_busy": (True, 503),
    "assembly_done": (False, 409),
    "no_staging_space": (False, 409),
    # hand placement (a person places a group, additive to copperlint/assembly@0)
    "needs_person": (False, 409),
    "person_only": (False, 403),
    "hand_group": (False, 409),
    "hand_scope": (False, 409),
    "hand_incomplete": (False, 409),
    "hand_hard": (False, 409),
    # placement variants (copperlint/variants@0): a set that cannot start
    "copper_held": (False, 409),
    "nothing_placed": (False, 409),
}


class ServiceError(Exception):
    """Raised by the service layer; the API turns it into JSON, the MCP layer into ``isError`` results."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool | None = None,
        details: dict[str, Any] | None = None,
        http_status: int | None = None,
        hint: str | None = None,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        default_retry, default_status = CODES.get(code, (False, 500))
        self.code = code
        self.message = message
        self.retryable = default_retry if retryable is None else retryable
        self.details = details
        self.http_status = default_status if http_status is None else http_status
        self.hint = hint
        self.headers = headers or []

    def to_dict(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message, "retryable": self.retryable}
        if self.hint:
            err["hint"] = self.hint
        if self.details:
            err["details"] = self.details
        return {"error": err}
