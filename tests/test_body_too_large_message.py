"""``bodyTooLargeMessage``: the app's own message for the guard's 413
(fancy-conformance SPEC 3.1). The shared rows cover the text, the precedence and
the refusals; these cover what only Python can get wrong.

Written BEFORE the implementation; every test here failed first.
"""

# No `from __future__ import annotations`: FastAPI must see the real classes of
# the endpoints defined inside the tests below (see tests/runner.py).
from typing import Any

import pytest

import fancy_http_guard as g
from asgi import request
from runner import HAVE_STARLETTE

SPLIT = "Split the upload into smaller files and try again."
OCTETS = {"content-type": "application/octet-stream"}


async def reads_the_body(scope: Any, receive: Any, send: Any) -> None:
    while (await receive()).get("more_body"):
        pass
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def test_there_is_no_default() -> None:
    assert "bodyTooLargeMessage" not in g.DEFAULTS
    assert "bodyTooLargeMessage" not in g.settings()


def test_an_upload_cut_off_mid_stream_gets_the_message_too() -> None:
    # Not JSON, no Content-Length: refused while the APPLICATION is reading.
    mw = g.GuardMiddleware(reads_the_body, limits={"maxBodyBytes": 100, "bodyTooLargeMessage": SPLIT})
    r = request(mw, headers=OCTETS, body=b"x" * 5000)
    assert r.status == 413
    body = r.json()
    assert body.pop("requestId")
    assert body == {
        "error": "body_too_large",
        "message": SPLIT,
        "limit": {"name": "maxBodyBytes", "max": 100},
        "customMessage": True,
    }


def test_a_callback_is_refused_and_never_called() -> None:
    called = []

    def build(*args: Any) -> str:
        called.append(args)
        return SPLIT

    with pytest.raises(ValueError, match="bodyTooLargeMessage must"):
        g.settings({"bodyTooLargeMessage": build})
    with pytest.raises(ValueError, match="bodyTooLargeMessage must"):
        g.guard(bodyTooLargeMessage=build)
    assert called == []


def test_bytes_are_refused() -> None:
    with pytest.raises(ValueError, match="bodyTooLargeMessage must"):
        g.settings({"bodyTooLargeMessage": SPLIT.encode()})


def test_text_that_cannot_be_encoded_is_refused_at_startup() -> None:
    # A lone surrogate is a legal Python str and not legal UTF-8: accepted, it
    # would turn every 413 on the route into a crash.
    with pytest.raises(ValueError, match="bodyTooLargeMessage must"):
        g.settings({"bodyTooLargeMessage": "Too big" + chr(0xD800)})


@pytest.mark.skipif(not HAVE_STARLETTE, reason="covered by the main test job; this job proves zero dependencies")
class TestThroughFastAPI:
    def app(self) -> Any:
        from fastapi import FastAPI
        from starlette.exceptions import HTTPException
        from starlette.requests import Request

        api = FastAPI()

        @api.post("/imports")
        @g.guard(profile="small", bodyTooLargeMessage=SPLIT)
        async def imports(request: Request) -> int:
            return len(await request.body())

        @api.post("/busy")
        async def busy() -> None:
            raise HTTPException(429, headers={"Retry-After": "30"})

        g.install(api, limits={"bodyTooLargeMessage": "From the app."}, profiles={"small": {"maxBodyBytes": 100}})
        return api

    def test_an_inline_message_over_a_profile(self) -> None:
        r = request(self.app(), path="/imports", headers=OCTETS, body=b"x" * 5000)
        assert r.status == 413
        assert r.json()["message"] == SPLIT
        assert r.json()["customMessage"] is True
        assert r.json()["limit"] == {"name": "maxBodyBytes", "max": 100}

    def test_a_rate_limit_in_the_same_app_keeps_its_own_sentence(self) -> None:
        r = request(self.app(), path="/busy", body=b"")
        assert r.status == 429
        assert r.json()["message"] == "Too many requests. Try again in 30 seconds."
        assert "customMessage" not in r.json()
