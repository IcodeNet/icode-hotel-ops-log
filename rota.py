"""The client for the staff rota system, from Module 4: four timeouts, a cap on calls in flight, a rate limit, and
retries with a deadline.

This file is written for you, and the same in the starter and the solution. Steps 4.1 to 4.4 explain every part of
it; here the cap of step 4.2 is shared by every request, and the rate limit keeps to the retries' deadline.
Everything here is synthetic: acme-hotels is an invented hotel group, and its staff rota system does not exist.
"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx
from pydantic import BaseModel, Field, SecretStr, ValidationError
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception

# Where the rota system would be. Names that end in .test are reserved for testing (RFC 2606): no real computer has one.
ROTA_URL = "https://rota.acme-hotels.test"  # HTTPS: the key goes in every request
# The four limits from step 4.1, in seconds.
TIMEOUT = httpx.Timeout(connect=2.0, read=5.0, write=5.0, pool=1.0)
# The most calls to the rota system that start each second (step 4.3), and the most in flight at once (step 4.2).
PER_SECOND = 5.0
AT_ONCE = 4

# The statuses worth trying again: 408 Request Timeout, 429 Too Many Requests, 502 Bad Gateway, 503 Service
# Unavailable and 504 Gateway Timeout. Each says "not now", not "this request is wrong".
RETRY_STATUSES = frozenset({408, 429, 502, 503, 504})
# The most attempts for one call, the first one included.
ATTEMPTS = 4
# No retry begins whose wait would end more than this many seconds after the first attempt began.
DEADLINE = 10.0
# The back-off, in seconds: the longest wait after the first failed attempt, doubled after each one, up to MOST_WAIT.
FIRST_WAIT = 0.5
MOST_WAIT = 4.0

# Why a call to the rota system failed, in the words that the duty manager's screen shows.
TIMED_OUT = "the rota system did not answer in time"
UNREACHABLE = "the rota system could not be reached"
REFUSED = "the rota system refused our key"
SLOW_DOWN = "the rota system asked us to slow down"
FAILED = "the rota system had a problem of its own"
NOT_A_ROTA = "the rota system's answer is not a rota"


class RotaError(Exception):
    """A call to the rota system failed. The message is one of the reasons above.

    safe_to_retry says whether the same request may be sent again, and retry_after holds the rota system's
    Retry-After header, as it was sent, when it sent one.
    """

    def __init__(self, reason: str, *, safe_to_retry: bool = False, retry_after: str | None = None) -> None:
        super().__init__(reason)
        self.safe_to_retry = safe_to_retry
        self.retry_after = retry_after


class Staff(BaseModel):
    """One member of staff on shift, as the rota system describes them."""

    name: str = Field(min_length=1, max_length=60)
    role: Literal["engineer", "housekeeping", "duty manager"]


class Rota(BaseModel):
    """The rota system's answer for one day. Fields that it adds later are ignored, Pydantic's default."""

    day: date
    on_shift: list[Staff]


class RateLimit:
    """At most `per_second` calls start each second, spaced evenly: one every 1 / per_second seconds (step 4.3).

    `clock` gives the time in seconds and `sleep` waits; a test passes fakes of both, so that it never waits.
    """

    def __init__(
        self,
        per_second: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if per_second <= 0:
            raise ValueError("per_second must be more than 0")
        self.interval = 1 / per_second
        self.clock = clock
        self.sleep = sleep
        # The earliest time at which the next call may start. Nothing has started yet, so any time will do.
        self.next_start = float("-inf")

    async def wait(self, *, latest: float | None = None) -> bool:
        """Wait until the next call may start, and give True.

        The call's start is the later of now and next_start. Claim it at once, by moving next_start one interval on,
        before any await, so that two waiting calls never claim the same start. Then sleep until it, if it is later
        than now; when it is now, do not sleep at all. When `latest` is given and the start would be after it, claim
        nothing, do not wait, and give False: the call must not start (the retries' deadline, below). A sleep that ends
        after `latest` gives False too.
        """
        now = self.clock()
        start = max(now, self.next_start)
        if latest is not None and start > latest:
            return False
        self.next_start = start + self.interval
        if start > now:
            await self.sleep(start - now)
            # A sleep can end late. A start after `latest` is refused here too, so no call starts past the deadline.
            if latest is not None and self.clock() > latest:
                return False
        return True


def rota_client(key: SecretStr, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The async client for the rota system: its address, our key in every request, and the four limits."""
    headers = {"Authorization": f"Bearer {key.get_secret_value()}"}
    return httpx.AsyncClient(base_url=ROTA_URL, headers=headers, timeout=TIMEOUT, transport=transport)


async def engineers_on_shift(client: httpx.AsyncClient, day: date) -> list[str]:
    """One attempt: the engineers on shift on `day`, from GET /shifts?day=YYYY-MM-DD, as in step 4.2.

    A timeout or a failure to reach the system is safe to retry, and so is a status in RETRY_STATUSES, with its
    Retry-After header kept. 401 and 403 are REFUSED, and every other status that is not 200 is FAILED, not retried.
    """
    try:
        response = await client.get("/shifts", params={"day": day.isoformat()})
    except httpx.TimeoutException:
        raise RotaError(TIMED_OUT, safe_to_retry=True) from None
    except httpx.TransportError:
        raise RotaError(UNREACHABLE, safe_to_retry=True) from None
    except httpx.DecodingError:
        raise RotaError(NOT_A_ROTA) from None
    status = response.status_code
    if status in RETRY_STATUSES:
        reason = {408: TIMED_OUT, 429: SLOW_DOWN}.get(status, FAILED)
        raise RotaError(reason, safe_to_retry=True, retry_after=response.headers.get("Retry-After"))
    if status in (401, 403):
        raise RotaError(REFUSED)
    if status != 200:
        raise RotaError(FAILED)
    try:
        rota = Rota.model_validate_json(response.content)
    except ValidationError:
        raise RotaError(NOT_A_ROTA) from None
    if rota.day != day:
        raise RotaError(NOT_A_ROTA)
    return [staff.name for staff in rota.on_shift if staff.role == "engineer"]


def utc_now() -> datetime:
    """The time now, in UTC: what a Retry-After date is compared with."""
    return datetime.now(UTC)


def retry_after_seconds(value: str | None, now: datetime) -> float | None:
    """How long a Retry-After header asks us to wait, in seconds, or None when there is none that makes sense.

    The header is either a whole number of seconds in the digits 0 to 9, such as "120", or a date, such as
    "Fri, 01 Jan 2027 00:00:30 GMT" (email.utils.parsedate_to_datetime reads it). A date gives the seconds from `now`
    until it, and 0.0 when it has passed. Spaces around the value are ignored; anything else is None.
    """
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):  # OverflowError: a year too large for a date
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, (when - now).total_seconds())


def backoff(attempt: int, rng: random.Random) -> float:
    """The wait after failed attempt number `attempt` (1 for the first), with full jitter.

    A random time from 0 to the cap, rng.uniform(0, cap), where the cap is FIRST_WAIT * 2 ** (attempt - 1), and never
    more than MOST_WAIT: up to 0.5, 1, 2, 4, 4 ... seconds.
    """
    return rng.uniform(0, min(MOST_WAIT, FIRST_WAIT * 2 ** (attempt - 1)))


async def engineers_with_retries(
    client: httpx.AsyncClient,
    day: date,
    limit: RateLimit,
    *,
    in_flight: asyncio.Semaphore | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: random.Random | None = None,
    now: Callable[[], datetime] = utc_now,
) -> list[str]:
    """engineers_on_shift, tried again with tenacity's AsyncRetrying after a failure that is safe to retry.

    - Every attempt holds `in_flight` while it runs, when one is given, so that at most AT_ONCE calls are in flight
      (step 4.2); it is let go before each back-off wait. Then the attempt waits for `limit`, and calls
      engineers_on_shift.
    - Retry only a RotaError whose safe_to_retry is true; any other error is raised at once.
    - Wait before each retry for the rota system's Retry-After, read by retry_after_seconds with now(), when it
      sent one that makes sense, and otherwise for backoff(attempt, rng).
    - Stop after ATTEMPTS attempts, or when the time since the first attempt began, measured with `clock`, plus the
      next wait would pass DEADLINE: the deadline decides whether another attempt may begin, and each attempt is
      limited only by its four timeouts. The rate limit keeps to the deadline too: an attempt whose turn in `limit`
      would come after it does not begin, and the last RotaError is raised (TIMED_OUT when there was none). `limit`
      and the retries must use the same clock.
    - After the last attempt, raise its RotaError itself (reraise=True). `sleep` does every wait.
    """
    rng = rng or random.Random()
    started = clock()
    gate = in_flight or asyncio.Semaphore(AT_ONCE)
    last: list[RotaError] = []
    past_deadline = False

    def wait(state: RetryCallState) -> float:
        error = state.outcome.exception() if state.outcome else None
        asked = retry_after_seconds(error.retry_after, now()) if isinstance(error, RotaError) else None
        return asked if asked is not None else backoff(state.attempt_number, rng)

    def stop(state: RetryCallState) -> bool:
        return state.attempt_number >= ATTEMPTS or clock() - started + state.upcoming_sleep > DEADLINE

    def worth_retrying(error: BaseException) -> bool:
        return isinstance(error, RotaError) and error.safe_to_retry and not past_deadline

    retrying = AsyncRetrying(retry=retry_if_exception(worth_retrying), wait=wait, stop=stop, sleep=sleep, reraise=True)
    async for attempt in retrying:
        with attempt:
            async with gate:
                if not await limit.wait(latest=started + DEADLINE):
                    past_deadline = True
                    raise last[-1] if last else RotaError(TIMED_OUT)
                try:
                    return await engineers_on_shift(client, day)
                except RotaError as error:
                    last.append(error)
                    raise
    raise AssertionError("tenacity ends with an answer or an error")


class RotaService:
    """What the maintenance service keeps for the rota system for its whole life: one client, one rate limit and one
    cap on calls in flight.

    Every request shares them, so the connections in the client's pool are reused, and the limit and the cap count
    every call the service makes.
    `clock` and `sleep` go to the retries; a test passes fakes of both, so that it never waits.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        limit: RateLimit,
        *,
        at_once: int = AT_ONCE,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.client = client
        self.limit = limit
        # Shared by every request: at most `at_once` calls to the rota system in flight, from the whole service.
        self.in_flight = asyncio.Semaphore(at_once)
        self.clock = clock
        self.sleep = sleep

    async def engineers(self, day: date) -> list[str]:
        """The engineers on shift on `day`, with the retries of step 4.4. Every failure is one RotaError."""
        return await engineers_with_retries(
            self.client, day, self.limit, in_flight=self.in_flight, clock=self.clock, sleep=self.sleep
        )
