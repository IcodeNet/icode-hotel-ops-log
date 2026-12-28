"""The service's edges from Module 5, given to every Module 6 step: the report and its rules, safe error answers, the
request log with its request id, and the health answer. Nothing in this file talks to the database.

Everything here is synthetic: acme-hotels is an invented hotel group. Read it, and change it only in your own copy.
"""

import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal, TextIO

import structlog
from fastapi import Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError

ROOMS = frozenset({"101", "102", "103", "201", "202", "214", "215", "301", "312"})
# A job's id: "job-" and its number, in four digits or more (step 5.1).
JOB_ID = r"^job-(?:[0-9]{4}|[1-9][0-9]{4,})$"
NO_SUCH_JOB = "no job has this id"
# The header that carries a caller's key, and the words of the 401 Unauthorized answer. The words are the same for a
# missing key and a wrong one, so the answer never tells a caller which it was.
KEY_HEADER = "X-API-Key"
NO_KEY = "a valid X-API-Key header is required"

# The header that carries a request's id, both ways. A caller's id is kept only when it is plain: 8 to 64 letters,
# digits or "-". Anything else could break a log line or fill the logs, so the service makes its own id instead.
REQUEST_ID_HEADER = "X-Request-ID"
PLAIN_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
# The path that a request log line gives when no endpoint matched the request. A matched request logs its route's
# template, such as /jobs/{job_id}, never the path that was sent, which could hold anything.
UNMATCHED = "unmatched"

# The largest request body the service reads, in bytes: 16 KiB (16 x 1,024 bytes). A report is a few hundred bytes.
MAX_BODY = 16_384

# The words of each problem in a 422 answer, by Pydantic's error type, as in step 2.2. Placeholders such as
# {min_length} come from the model's own rules, never from the input.
PROBLEMS = {
    "missing": "is required",
    "extra_forbidden": "is not a field this service accepts",
    "string_type": "must be text",
    "string_too_short": "must have at least {min_length} characters",
    "string_too_long": "must have at most {max_length} characters",
    "literal_error": "must be one of {expected}",
    "bool_parsing": "must be true or false",
    "bool_type": "must be true or false",
    "int_type": "must be a whole number",
    "int_parsing": "must be a whole number",
    "greater_than_equal": "must be at least {ge}",
    "unknown_room": "is not on the hotel's room list",
    "engineer_needed": "is needed to assign a job, and only then",
    "model_attributes_type": "must be a JSON object",
    "json_invalid": "is not valid JSON",
    "date_from_datetime_parsing": "must be a date, such as 2026-12-28",
}
# A pattern's words depend on the field, since several fields have one.
PATTERNS = {
    "room": "must be a room number of three digits, such as 214",
    "job_id": "must be a job id, such as job-0001",
    "Idempotency-Key": "must be 8 to 64 letters, digits or -",
    "engineer": "must be a name: letters, spaces, full stops, apostrophes or hyphens",
}
# The words for any other error type, or a pattern on another field.
FALLBACK = "is not valid"
# A field name is repeated only when it is short and plain (step 2.2): letters, digits, "_" and "-", the last for
# header names such as Idempotency-Key. Any other name is UNKNOWN_FIELD.
PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,40}")
UNKNOWN_FIELD = "unknown field"
# An answer lists at most this many problems, and says how many more there are.
MAX_ERRORS = 10
# The words of every 500 Internal Server Error answer, whatever went wrong.
BROKEN = "the service had a problem of its own"

Urgency = Literal["low", "normal", "urgent"]


class Report(BaseModel):
    """One maintenance report, with the field rules and validators of step 2.2."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True, hide_input_in_errors=True)

    room: str = Field(pattern=r"^[0-9]{3}$", examples=["214"])
    issue: str = Field(min_length=3, max_length=200, examples=["leaking tap in the bathroom"])
    urgency: Urgency
    guest_in_room: bool = False

    @field_validator("urgency", mode="before")
    @classmethod
    def urgency_in_lower_case(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("room")
    @classmethod
    def room_exists(cls, room: str) -> str:
        if room not in ROOMS:
            raise PydanticCustomError("unknown_room", "this room is not on the hotel's room list")
        return room


# Each urgency's first place in the duty manager's queue (step 3.1).
PLACE = {"urgent": 1, "normal": 3, "low": 5}


def place_in_queue(urgency: Urgency, guest_in_room: bool) -> int:
    """A job's place in the duty manager's queue, from 1 (do it first) to 6 (do it last), as in step 3.1.

    Urgent jobs are 1 and 2, normal jobs 3 and 4, low jobs 5 and 6; a guest in the room takes the first of the two.
    """
    place = PLACE[urgency]
    return place if guest_in_room else place + 1


def configure_logging(stream: TextIO = sys.stdout) -> None:
    """Make every log line one JSON object on `stream`: the event, the values bound to this request (such as its
    request_id), the level and the time in UTC (step 5.5). A test passes a StringIO and reads the lines back."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.WriteLoggerFactory(file=stream),
        cache_logger_on_first_use=False,
    )


log = structlog.get_logger()


def safe_errors(errors: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Each of FastAPI's validation errors as {"field": ..., "problem": ...}, in order, as in step 5.3.

    The first part of the location says where the value came from ("body", "path", "query" or "header") and is left
    out. Nothing in the answer comes from the input, and nothing from Pydantic's own message.
    """
    answers = []
    for detail in errors:
        parts = list(detail["loc"])[1:]
        if detail["type"] == "json_invalid" or not parts:
            field = "report"
        elif all(isinstance(part, int) or PLAIN_NAME.fullmatch(str(part)) for part in parts):
            field = ".".join(str(part) for part in parts)
        else:
            field = UNKNOWN_FIELD
        if detail["type"] == "string_pattern_mismatch":
            problem = PATTERNS.get(field, FALLBACK)
        else:
            problem = PROBLEMS.get(detail["type"], FALLBACK).format(**detail.get("ctx", {}))
        answers.append({"field": field, "problem": problem})
    return answers


def unprocessable(errors: list[dict[str, str]]) -> JSONResponse:
    """A 422 Unprocessable Content answer: {"errors": [...]} with the first MAX_ERRORS errors, and "more_errors", the
    number left out, when there are more."""
    reply: dict[str, object] = {"errors": errors[:MAX_ERRORS]}
    if len(errors) > MAX_ERRORS:
        reply["more_errors"] = len(errors) - MAX_ERRORS
    return JSONResponse(reply, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)


async def validation_failed(request: Request, error: RequestValidationError) -> JSONResponse:
    """FastAPI's RequestValidationError as 422 Unprocessable Content, with safe_errors' words."""
    return unprocessable(safe_errors(error.errors()))


def request_id_header() -> dict[str, str] | None:
    """The X-Request-ID header for an answer that an exception handler makes, outside log_requests (step 5.5)."""
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    return {REQUEST_ID_HEADER: request_id} if isinstance(request_id, str) else None


async def unexpected_failure(request: Request, error: Exception) -> JSONResponse:
    """Any error that no other handler answers, as 500 Internal Server Error with {"detail": BROKEN}: never the
    error's message or where it happened. The server still logs the error in full, for the team that runs it."""
    log.error("unexpected_error", error=type(error).__name__)
    return JSONResponse(
        {"detail": BROKEN}, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, headers=request_id_header()
    )


def request_id_for(sent: str | None) -> str:
    """The id for this request: the caller's X-Request-ID when PLAIN_REQUEST_ID matches it in full, and otherwise a
    new one, uuid.uuid4().hex (32 hexadecimal digits), as in step 5.5."""
    if sent is not None and PLAIN_REQUEST_ID.fullmatch(sent):
        return sent
    return uuid.uuid4().hex


async def log_requests(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Middleware: one "request" log line for every request, and its id in the answer's X-Request-ID header, as in
    step 5.5. The line gives the method, the route's template (never the path that was sent), the status and the
    time taken in milliseconds."""
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(request_id=request_id_for(request.headers.get(REQUEST_ID_HEADER)))
    started = time.perf_counter()

    def done(status_code: int) -> None:
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        route = request.scope.get("route")
        path = route.path if isinstance(route, APIRoute) else UNMATCHED
        log.info("request", method=request.method, path=path, status=status_code, duration_ms=duration_ms)

    try:
        response = await call_next(request)
    except Exception:
        done(status.HTTP_500_INTERNAL_SERVER_ERROR)
        raise
    done(response.status_code)
    response.headers[REQUEST_ID_HEADER] = structlog.contextvars.get_contextvars()["request_id"]
    return response


class Health(BaseModel):
    """The answer of the health checks."""

    status: Literal["ok", "ready", "not ready"]
