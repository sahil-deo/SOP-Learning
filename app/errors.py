"""Application errors.

Every error carries a message that is safe to show a user. Technical detail goes in `detail`, which is logged
server-side with the error's reference id and never sent to the client.
"""
import logging
import uuid

log = logging.getLogger("sop")


class AppError(Exception):
    status = 500
    code = "internal_error"
    message = "Something went wrong on our side."
    hint = "Please try again. If it keeps happening, contact your admin and quote the reference."
    retryable = True

    def __init__(self, message: str | None = None, *, hint: str | None = None, detail: str | None = None,
                 retryable: bool | None = None):
        super().__init__(message or self.message)
        self.message = message or self.message
        if hint is not None:
            self.hint = hint
        if retryable is not None:
            self.retryable = retryable
        self.detail = detail
        self.error_id = uuid.uuid4().hex[:8]

    def payload(self) -> dict:
        return {"code": self.code, "message": self.message, "hint": self.hint,
                "retryable": self.retryable, "error_id": self.error_id}


class UserError(AppError):
    status = 400
    code = "invalid_input"
    message = "That input isn't valid."
    hint = "Check it and try again."
    retryable = False


class Unauthorized(AppError):
    status = 401
    code = "unauthenticated"
    message = "Please log in to continue."
    hint = None
    retryable = False


class Forbidden(AppError):
    status = 403
    code = "forbidden"
    message = "You don't have permission to do that."
    hint = None
    retryable = False


class NotFound(AppError):
    status = 404
    code = "not_found"
    message = "That no longer exists."
    hint = None
    retryable = False


class Conflict(AppError):
    status = 409
    code = "conflict"
    message = "That can't be done right now."
    hint = None
    retryable = False


class AIConfigError(AppError):
    status = 503
    code = "ai_not_configured"
    message = "The AI service isn't set up yet."
    hint = "Ask an admin to check the AI provider settings."
    retryable = False


class AIAuthError(AppError):
    status = 503
    code = "ai_auth_failed"
    message = "The AI service rejected our credentials."
    hint = "Ask an admin to check the AI provider API key."
    retryable = False


class AIRateLimited(AppError):
    status = 429
    code = "ai_rate_limited"
    message = "The AI service is busy right now."
    hint = "Wait a moment and try again."

    def __init__(self, message=None, *, retry_after: float | None = None, **kwargs):
        if retry_after and "hint" not in kwargs:
            kwargs["hint"] = f"Try again in about {max(1, round(retry_after))} seconds."
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class AIRequestTooLarge(AppError):
    status = 413
    code = "ai_request_too_large"
    message = "This document is too large for the AI service's current limits."
    hint = "Try a shorter SOP, split it into parts, or switch to an AI provider with higher limits."
    retryable = False


class AIUnavailable(AppError):
    status = 503
    code = "ai_unavailable"
    message = "Couldn't reach the AI service."
    hint = "Check the connection and try again in a minute."


class AIRequestFailed(AppError):
    status = 502
    code = "ai_request_failed"
    message = "The AI service couldn't process this request."
    hint = "Try again. If it keeps failing, try a shorter or simpler document."


class AIBadOutput(AppError):
    status = 502
    code = "ai_bad_output"
    message = "The AI returned an incomplete result."
    hint = "Try again. It usually works on a second attempt."


def report(exc: BaseException) -> AppError:
    """Turn any exception into an AppError that is safe to send, logging the technical detail with its reference id."""
    err = exc if isinstance(exc, AppError) else AppError(detail=repr(exc))
    if not isinstance(exc, AppError):
        log.error("[%s] unexpected error", err.error_id, exc_info=exc)
    elif err.status >= 500 or err.detail:
        log.warning("[%s] %s: %s", err.error_id, err.code, err.detail or err.message)
    return err
