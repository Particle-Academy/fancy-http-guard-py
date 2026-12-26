"""Hostile and off-contract input to the normaliser. The contract's own rows run
in test_conformance.py; these are the mistakes a Python port would make."""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from datetime import UTC, datetime
from email.message import Message

import pytest

from fancy_http_guard import NormalisedError, normalise, normalise_response

CANARY = "SQLSTATE[42S02] users@10.0.0.4 /srv/app/.env"
DEFAULT_400 = "The request could not be understood."


def norm(status: int, body: object, **options: object) -> NormalisedError:
    raw = body if isinstance(body, (str, bytes)) else json.dumps(body)
    got = normalise(status, {}, raw, **options)  # type: ignore[arg-type]
    assert got is not None
    return got


@pytest.mark.parametrize("status", [0, 500, 502, 503, 599])
@pytest.mark.parametrize(
    "body",
    [
        {"error": "server_error", "message": CANARY, "field": "a"},
        {"error": "e", "message": "x", "errors": [{"message": CANARY, "field": CANARY}]},
        {"detail": CANARY},
        {"detail": [{"loc": ["body", CANARY], "msg": CANARY}]},
        {"message": CANARY, "errors": {CANARY: [CANARY]}},
        CANARY,
    ],
)
def test_a_5xx_never_shows_server_text(status: int, body: object) -> None:
    got = norm(status, body)
    assert "SQLSTATE" not in json.dumps(got.to_dict())
    assert got.fields == {}


UNREADABLE: dict[str, str | bytes] = {
    "open brackets": "[" * 60_000,
    "open objects": '{"a":' * 10_000,
    "deep and closed": '{"detail":"Deep.","x":' + "[" * 5000 + "]" * 5000 + "}",
    "NaN": '{"detail":"x","n":NaN}',
    "-Infinity": '{"detail":"x","n":-Infinity}',
    "invalid UTF-8": b'{"detail":"\xff\xfe"}',
    "a byte order mark": b'\xef\xbb\xbf{"detail":"x"}',
    "an unpaired surrogate in the text": '{"detail":"\ud800"}',
    "a raw control character": '{"detail":"raw \x01 control"}',
    "trailing text": '{"detail":"x"} trailing',
    "empty text": "",
    "empty bytes": b"",
    "NULs": "\x00" * 1000,
}


@pytest.mark.parametrize("name", UNREADABLE)
def test_an_unreadable_body_is_unrecognised_and_never_raises(name: str) -> None:
    assert norm(400, UNREADABLE[name]).sentence == DEFAULT_400


def test_nesting_past_the_interpreters_own_limit_is_unrecognised_when_the_cap_is_raised() -> None:
    n = sys.getrecursionlimit() * 200
    body = '{"detail":"Deep.","x":' + "[" * n + "]" * n + "}"
    assert norm(400, body, max_depth=10**9, max_body_bytes=10**9).sentence == DEFAULT_400


def test_a_lone_surrogate_in_a_key_is_refused() -> None:
    got = norm(422, r'{"message":"x","errors":{"a\udc00":["Bad."]}}')
    assert got.fields == {}
    assert got.sentence == "Some fields need attention."


def test_an_absurd_number_does_not_lose_the_message() -> None:
    assert norm(410, '{"detail":"Gone for good.","n":' + "9" * 5000 + "}").sentence == "Gone for good."


@pytest.mark.parametrize("value", ["true", "-1", "1.5", '"30"', "1e400", "9" * 500, "2147483648"])
def test_a_retry_that_is_not_a_count_is_ignored(value: str) -> None:
    assert norm(429, '{"error":"rate_limited","message":"x","retryAfter":' + value + "}").retry_after is None


def test_an_integral_float_is_an_integer_as_in_json_schema() -> None:
    assert norm(429, '{"error":"rate_limited","message":"x","retryAfter":30.0}').retry_after == 30


def test_the_body_limit_counts_utf8_bytes_and_is_inclusive() -> None:
    body = json.dumps({"detail": "é" * 100}, ensure_ascii=False)
    size = len(body.encode())
    for form in (body, body.encode()):
        assert norm(400, form, max_body_bytes=size).sentence == "é" * 100
        assert norm(400, form, max_body_bytes=size - 1).sentence == DEFAULT_400


def test_the_other_limits_are_settings() -> None:
    assert norm(400, '{"detail":"Deep.","x":[[[]]]}', max_depth=4).sentence == "Deep."
    assert norm(400, '{"detail":"Deep.","x":[[[]]]}', max_depth=3).sentence == DEFAULT_400
    assert norm(400, {"detail": "abcdefghij"}, max_message_length=5).sentence == "abcd…"
    got = normalise(410, {"X-Trace": "t-1", "x-request-id": "r-1"}, None, request_id_header="x-trace")
    assert got is not None
    assert got.request_id == "t-1"


@pytest.mark.parametrize("name", ["max_body_bytes", "max_depth", "max_message_length"])
@pytest.mark.parametrize("value", [0, -1, True, 1.5, None, "9"])
def test_a_bad_limit_is_refused(name: str, value: object) -> None:
    with pytest.raises(ValueError, match=name):
        normalise(400, {}, None, **{name: value})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=name):
        normalise_response(None, **{name: value})  # type: ignore[arg-type]


def test_a_request_id_with_a_newline_is_refused_in_the_header_and_the_body() -> None:
    body = json.dumps({"error": "gone", "message": "m", "requestId": "r-2\n"})
    got = normalise(410, {"x-request-id": "r-1\n"}, body)
    assert got is not None
    assert got.request_id is None


def test_headers_may_be_pairs_bytes_lists_or_a_message_and_the_first_value_wins() -> None:
    message = Message()
    message["Retry-After"] = "5"
    message["Retry-After"] = "9"
    for headers in (
        [("Retry-After", "5"), ("retry-after", "9")],
        [(b"Retry-After", b"5")],
        {"RETRY-AFTER": ["5"]},
        message,
    ):
        got = normalise(429, headers, None)  # type: ignore[arg-type]
        assert got is not None
        assert got.retry_after == 5
    got = normalise(429, {"retry-after": []}, None)
    assert got is not None
    assert got.retry_after is None


@pytest.mark.parametrize(
    ("header", "now", "expected"),
    [
        ("Thu, 12 Nov 2026 10:00:45 GMT", datetime(2026, 11, 12, 10, 0, 0, 1, tzinfo=UTC), 45),
        ("Thu, 12 Nov 2026 10:00:45 GMT", "2026-11-12T10:00:00", 45),
        ("Thu, 12 Nov 2026 10:00:45 GMT", "2026-11-12T12:00:00+02:00", 45),
        ("Thu, 12 Nov 2026 09:59:60 GMT", "2026-11-12T09:59:00Z", 60),
        ("Thu, 12 Nov 0000 10:00:45 GMT", "2026-11-12T10:00:00Z", None),
        ("Fri, 99 Dec 9999 10:00:45 GMT", "2026-11-12T10:00:00Z", None),
        ("Thu, 12 Nov 2026 10:00:45 GMT", "not a date", None),
        ("٣٠", None, None),
        ("30\n", None, 30),
        ("1" * 11, None, None),
        (" " * 100 + "5", None, None),
    ],
)
def test_retry_after(header: str, now: datetime | str | None, expected: int | None) -> None:
    got = normalise(429, {"retry-after": header}, None, now=now)
    assert got is not None
    assert got.retry_after == expected


class Endless:
    def __init__(self, status: int = 400, fail_after: int | None = None) -> None:
        self.status = status
        self.headers: dict[str, str] = {}
        self.pulled = 0
        self.fail_after = fail_after

    def read(self, n: int) -> bytes:
        if self.fail_after is not None and self.pulled >= self.fail_after:
            raise OSError("connection reset")
        self.pulled += n
        return b"a" * n


def test_an_endless_body_is_read_one_byte_past_the_cap() -> None:
    body = Endless()
    got = normalise_response(body)
    assert got is not None
    assert got.sentence == DEFAULT_400
    assert body.pulled == 65_537


def test_a_body_that_fails_midway_is_unrecognised() -> None:
    got = normalise_response(Endless(fail_after=8192))
    assert got is not None
    assert got.sentence == DEFAULT_400


def test_a_success_is_none_and_its_body_is_not_read() -> None:
    body = Endless(status=200)
    assert normalise_response(body) is None
    assert body.pulled == 0


def test_a_urllib_error() -> None:
    headers = Message()
    headers["X-Request-Id"] = "r-1"
    with urllib.error.HTTPError(
        "https://example.com", 410, "Gone", headers, io.BytesIO(b'{"detail":"Expired."}')
    ) as error:
        got = normalise_response(error)
    assert got == NormalisedError(410, "gone", "Expired.", {}, None, "r-1")
