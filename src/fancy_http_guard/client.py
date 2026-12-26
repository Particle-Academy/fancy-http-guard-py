"""The HTTP-client side of the contract (fancy-conformance suites/http/SPEC.md
section 6): any error response from an upstream, as one sentence. Runs the same
``http/error-envelope`` rows as the TypeScript and Laravel normalisers.

    error = normalise(response.status_code, response.headers, response.content)
    if error is not None:          # None for a status from 100 to 399
        show(error.sentence, error.fields)

The body is text this package did not author. A 5xx never shows any of it,
fields included. Over ``max_body_bytes``, nested past ``max_depth``, badly
encoded or not a JSON object, it is unrecognised and the status alone decides.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from . import sentences as s
from .envelope import CODE

CLIENT_DEFAULTS: Mapping[str, Any] = {
    "max_body_bytes": 65_536,
    "max_depth": 64,
    "max_message_length": 300,
    "request_id_header": "x-request-id",
}

Headers = Mapping[str, Any] | Iterable[tuple[Any, Any]]

_RID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_SECONDS = re.compile(r"[0-9]{1,10}")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_IMF_FIXDATE = re.compile(
    r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), ([0-9]{2}) (" + "|".join(_MONTHS) + r") ([0-9]{4})"
    r" ([0-9]{2}):([0-9]{2}):([0-9]{2}) GMT"
)
_LOCATIONS = ("body", "query", "path", "header", "cookie")
_MAX_RETRY = 2_147_483_647
# The largest integer every runtime holds exactly. A count over it is not one.
_MAX_COUNT = 2**53 - 1
_READ_CHUNK = 8192


@dataclass(frozen=True)
class NormalisedError:
    """An error response as one sentence."""

    status: int
    code: str
    sentence: str
    fields: dict[str, str] = field(default_factory=dict)
    retry_after: int | None = None
    request_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """The contract's own names, as the TypeScript and PHP twins return them."""
        return {
            "status": self.status,
            "code": self.code,
            "sentence": self.sentence,
            "fields": dict(self.fields),
            "retryAfter": self.retry_after,
            "requestId": self.request_id,
        }


def normalise(
    status: int,
    headers: Headers | None = None,
    body: str | bytes | None = None,
    *,
    now: datetime | str | None = None,
    max_body_bytes: int = CLIENT_DEFAULTS["max_body_bytes"],
    max_depth: int = CLIENT_DEFAULTS["max_depth"],
    max_message_length: int = CLIENT_DEFAULTS["max_message_length"],
    request_id_header: str = CLIENT_DEFAULTS["request_id_header"],
) -> NormalisedError | None:
    """An error response, already read, as one sentence.

    ``None`` for a status from 100 to 399. Use status 0 when there was no
    response at all. ``now`` (a datetime or an ISO 8601 string, UTC when it
    names no zone) is only needed to read a ``Retry-After`` given as a date.
    """
    _check_limits(max_body_bytes=max_body_bytes, max_depth=max_depth, max_message_length=max_message_length)
    if 100 <= status < 400:
        return None
    server_side = status == 0 or status >= 500
    client_side = 400 <= status < 500
    head = _headers(headers)
    b = _read(body, max_body_bytes, max_depth) or {}

    def clean(text: str) -> str:
        return s.sanitise(text, max_message_length)

    request_id = _request_id(head.get(request_id_header.lower())) or _request_id(b.get("requestId"))
    retry_after = _retry_after(head.get("retry-after"), now)
    if retry_after is None:
        given = _count(b.get("retryAfter"))
        retry_after = given if given is not None and given <= _MAX_RETRY else None

    code = s.status_defaults(status)[0]
    server_message: str | None = None
    messages: list[str] = []  # one per item, whether or not it names a field
    fields: dict[str, str] = {}
    limit: dict[str, Any] | None = None
    custom = ""

    def put(name: str, message: str) -> None:
        if name not in fields:
            fields[name] = clean(message)

    error, message, detail, errors = b.get("error"), b.get("message"), b.get("detail"), b.get("errors")
    if isinstance(error, str) and CODE.match(error) and isinstance(message, str):
        code, server_message = error, message
        limit = _limit(b.get("limit"))
        # The route's own words. Exactly `true`, and only for this one code.
        if code == "body_too_large" and b.get("customMessage") is True:
            custom = clean(message)
        for item in errors if isinstance(errors, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("message"), str):
                continue
            messages.append(item["message"])
            if isinstance(item.get("field"), str):
                put(item["field"], item["message"])
        if isinstance(b.get("field"), str):
            put(b["field"], message)
    elif isinstance(detail, list) and detail and all(_is_fastapi_item(d) for d in detail):
        if client_side:
            code = "validation_failed"
        for d in detail:
            messages.append(d["msg"])
            loc = d["loc"]
            if loc and isinstance(loc[0], str) and loc[0] in _LOCATIONS:
                loc = loc[1:]
            path = ".".join(p if isinstance(p, str) else json.dumps(p, separators=(",", ":")) for p in loc)
            if path:
                put(path, d["msg"])
    elif isinstance(detail, str):
        server_message = detail
    elif isinstance(errors, dict) and all(isinstance(v, (str, list)) for v in errors.values()):
        if client_side:
            code = "validation_failed"
        for name, v in errors.items():
            first = v if isinstance(v, str) else next((x for x in v if isinstance(x, str)), None)
            if first is not None:
                messages.append(first)
                put(name, first)
        server_message = message if isinstance(message, str) else None
    elif isinstance(message, str):
        server_message = message

    if server_side:
        # Nothing in the body is used, and a field message is server text too.
        sentence = s.server_sentence(status, retry_after, request_id)
        return NormalisedError(status, code, sentence, {}, retry_after, request_id)
    if code == "validation_failed" and messages:
        if len(messages) == 1:
            sentence = next(iter(fields.values())) if fields else clean(messages[0])
        else:
            sentence = f"{len(messages)} fields need attention."
        sentence = sentence or s.status_defaults(422)[1]
    elif code == "rate_limited" or status == 429:
        sentence = s.rate_limited(retry_after)
    elif custom:
        sentence = custom
    elif code == "body_too_large" and limit is not None:
        sentence = s.body_too_large(limit["max"], limit.get("actual"))
    elif code == "workbook_too_large" and limit is not None:
        sentence = s.workbook_sentence(limit)
    else:
        sentence = clean(server_message or "") or s.status_defaults(status)[1]
    return NormalisedError(status, code, sentence, fields, retry_after, request_id)


def normalise_response(
    response: Any,
    *,
    now: datetime | str | None = None,
    max_body_bytes: int = CLIENT_DEFAULTS["max_body_bytes"],
    max_depth: int = CLIENT_DEFAULTS["max_depth"],
    max_message_length: int = CLIENT_DEFAULTS["max_message_length"],
    request_id_header: str = CLIENT_DEFAULTS["request_id_header"],
) -> NormalisedError | None:
    """A standard-library response (``urllib.error.HTTPError``,
    ``http.client.HTTPResponse``, or anything with ``status``, ``headers`` and
    ``read(n)``) as one sentence.

    The body is read only for an error status, and only one byte past
    ``max_body_bytes``, so an endless body from an untrusted upstream is never
    read whole.
    """
    _check_limits(max_body_bytes=max_body_bytes, max_depth=max_depth, max_message_length=max_message_length)
    status = int(response.status)
    if 100 <= status < 400:
        return None
    return normalise(
        status,
        response.headers,
        _read_bounded(response, max_body_bytes),
        now=now,
        max_body_bytes=max_body_bytes,
        max_depth=max_depth,
        max_message_length=max_message_length,
        request_id_header=request_id_header,
    )


def _check_limits(**limits: Any) -> None:
    for name, value in limits.items():
        if type(value) is not int or value < 1:
            raise ValueError(f"fancy-http-guard: {name} must be a positive integer")


def _read_bounded(response: Any, cap: int) -> bytes | None:
    data = bytearray()
    try:
        while len(data) <= cap:
            chunk = response.read(min(_READ_CHUNK, cap + 1 - len(data)))
            if not chunk:
                return bytes(data)
            data += chunk
    except Exception:  # a body that failed mid-read is not one to trust
        return None
    return None


def _headers(headers: Headers | None) -> dict[str, str]:
    """Lowercased names. The first value wins, for a repeated name or a list."""
    out: dict[str, str] = {}
    if headers is None:
        return out
    for name, value in headers.items() if isinstance(headers, Mapping) or hasattr(headers, "items") else headers:
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        out.setdefault(_text(name).lower(), _text(value))
    return out


def _text(value: Any) -> str:
    return value.decode("latin-1") if isinstance(value, bytes) else str(value)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _integer(text: str) -> int | float:
    # Python refuses to convert a very long run of digits, which would make the
    # whole body unreadable for one absurd number. As a float it is only absurd.
    return int(text) if len(text) <= 20 else float(text)


def _read(body: str | bytes | None, max_bytes: int, max_depth: int) -> dict[str, Any] | None:
    if not body or len(body) > max_bytes:  # characters never outnumber bytes
        return None
    try:
        text = body if isinstance(body, str) else bytes(body).decode("utf-8")
        if isinstance(body, str) and len(body.encode("utf-8")) > max_bytes:
            return None
        value = json.loads(text, parse_constant=_refuse_constant, parse_int=_integer)
    except (ValueError, RecursionError):  # bad JSON, bad UTF-8, or nesting past the interpreter's own limit
        return None
    return value if isinstance(value, dict) and _acceptable(value, max_depth) else None


def _acceptable(value: Any, max_depth: int) -> bool:
    """Nesting within ``max_depth`` and no lone surrogate in any key or string.
    An explicit stack: nothing recurses."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        x, depth = stack.pop()
        if isinstance(x, str):
            if not _well_formed(x):
                return False
        elif isinstance(x, (dict, list)):
            if depth > max_depth:
                return False
            if isinstance(x, dict):
                if not all(_well_formed(k) for k in x):
                    return False
                x = x.values()
            stack.extend((e, depth + 1) for e in x)
    return True


def _well_formed(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _request_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _RID.fullmatch(value) else None


def _count(value: Any) -> int | None:
    """A non-negative integer. ``30.0`` is one in JSON, and ``true`` is not."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value if type(value) is int and 0 <= value <= _MAX_COUNT else None


def _limit(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        return None
    out: dict[str, Any] = {"name": value["name"]}
    for key in ("max", "actual"):
        if key == "actual" and key not in value:
            continue
        n = _count(value.get(key))
        if n is None:
            return None
        out[key] = n
    return out


def _is_fastapi_item(d: Any) -> bool:
    return isinstance(d, dict) and isinstance(d.get("loc"), list) and isinstance(d.get("msg"), str)


def _retry_after(header: str | None, now: datetime | str | None) -> int | None:
    if header is None or len(header) > 64:
        return None
    text = header.strip(" \t\r\n")
    if _SECONDS.fullmatch(text):
        return int(text)
    date = _IMF_FIXDATE.fullmatch(text)
    if date is None or now is None:
        return None
    day, month, year, hour, minute, second = date.groups()
    try:
        clock = datetime.fromisoformat(now) if isinstance(now, str) else now
        clock = clock if clock.tzinfo is not None else clock.replace(tzinfo=UTC)
        # Added up rather than constructed, so a leap second (:60) still reads.
        at = datetime(int(year), _MONTHS.index(month) + 1, 1, tzinfo=UTC) + timedelta(
            days=int(day) - 1, hours=int(hour), minutes=int(minute), seconds=int(second)
        )
        wait = at - clock
    except (ValueError, OverflowError):
        return None
    return max(0, -(-wait // timedelta(seconds=1)))
