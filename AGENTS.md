# Using fancy-http-guard (Python) — guide for agents

How an agent installs and uses this package in a consumer app. What the package
is, is in [README.md](./README.md). Notes for working ON this repo's code are in
[CONTRIBUTING.md](./CONTRIBUTING.md).

## Install

```bash
pip install fancy-http-guard
```

- Python `>=3.11`. Zero runtime dependencies: Starlette, FastAPI and
  holy-sheet (`fancy-holy-sheet`, for workbooks) are used when present, never
  required.

## Find it on the Fancy MCP server

Listed on the Fancy MCP catalog server (`https://ui.particle.academy/mcp`,
MCP id `fancy-ui`). Find it with `search-backend-packages` (stack
`python`). The Laravel twin is `particle-academy/fancy-http-guard`, and the
browser side that turns the envelope into a sentence is
`@particle-academy/fancy-http-errors`.

## API essentials

```python
from fastapi import FastAPI, Request
import fancy_http_guard as guard

app = FastAPI()
guard.install(app)  # 1 MiB, depth 32, 10,000 members, finite numbers


@app.post("/imports")
@guard.guard(profile="upload")  # 10 MiB for this route only
async def imports(request: Request):
    data = await request.body()
    sheet = request.state.fancy_guard.read_workbook(data, field="file")
```

- `install(app, limits=..., profiles=..., routes=..., request_id_header=...,
  trust_incoming_request_id=False)` for a Starlette or FastAPI app. Limits use
  the contract's camelCase names: `maxBodyBytes`, `maxDepth`, `maxListLength`,
  `maxErrors`, `finiteNumbers`, `maxMessageLength`, `bodyTooLargeMessage`,
  `workbook` (`maxRows`, `maxColumns`, `maxCells`).
- `maxMessageLength` (default 300, at most 4,000; more is refused at startup) is
  how many code points of the app's own sentence a public message keeps. For one
  long data-built refusal, set it on that error alone:
  `HttpError(422, text, error="rows_refused", public=True, max_message_length=2000)`
  or a `ValidationFailed` item's `"maxMessageLength": 2000`. An override over
  4,000 counts as 4,000 and reaches no other error or item.
- Per route: `@guard.guard(profile="upload")`, `@guard.guard(maxDepth=8)`, or the
  `routes` mapping by route name.
- **Your own 413 message:** `bodyTooLargeMessage` replaces the generated sentence
  of the guard's `body_too_large` answer:
  `@guard.guard(maxBodyBytes=2_097_152, bodyTooLargeMessage="Split the upload into
  smaller files and try again.")`. It goes wherever `maxBodyBytes` goes: `limits`,
  a profile, a `routes` entry or inline. It has no default. It is a fixed string
  of plain text, cut at `maxMessageLength`, and an empty or non-string value is
  refused. Only that answer uses it; a 413 you raise yourself carries its own
  message.
- Any other ASGI app: `GuardMiddleware(app, limits=...)`, raising `HttpError`
  and `ValidationFailed([{"field", "message"}])` instead of a framework's
  exceptions.
- Every error is one envelope: `{error, message, limit?, customMessage?, errors?,
  retryAfter?, requestId}`, with the request id also in `X-Request-Id` on every
  response. `customMessage` is `true` when `message` is your
  `bodyTooLargeMessage`, and absent otherwise.
- `request.state.fancy_guard.workbook_limits` is holy-sheet's `limits` option
  for the route; `read_workbook(data, limits, field=...)` reads under them.

### Reading an error your app received

```python
import urllib.error
import urllib.request

from fancy_http_guard import normalise, normalise_response

try:
    urllib.request.urlopen(url)
except urllib.error.HTTPError as e:
    error = normalise_response(e)  # reads at most max_body_bytes + 1 bytes

error = normalise(r.status_code, r.headers, r.content)  # httpx or requests, already read
```

- The result is `None` for a status from 100 to 399, else a `NormalisedError`:
  `status`, `code`, `sentence`, `fields`, `retry_after`, `request_id`, and
  `to_dict()` for the camelCase shape the TypeScript and PHP twins return.
- It reads this kit's envelope, FastAPI's `detail`, Laravel's `message` and
  `errors`, and falls back to a sentence for the status. A 5xx never shows the
  upstream's text.
- Use status `0` when there was no response at all.
- Limits are keyword arguments: `max_body_bytes=65536`, `max_depth=64`,
  `max_message_length=300`, `request_id_header="x-request-id"`. A limit that is
  not a positive integer raises `ValueError`.
- Pass `now=datetime.now(UTC)` to read a `Retry-After` given as a date. Without
  it the date is ignored.
- `sentence` and `fields` are plain text, not HTML. Escape them when you render.

## Traps

- **It is middleware on purpose.** A FastAPI dependency that checks the body
  runs after the parse it was meant to prevent; do not move the checks into
  dependencies.
- **A crash is a fixed 500, debug mode included.** The exception goes to the
  `fancy_http_guard` logger under the request id, never to the response. For a
  deliberate 5xx sentence, raise `HttpError(503, "...", error="maintenance",
  public=True)`.
- **Responses your app returns are never rewritten**; only the request-id header
  is added.
- **A bad setting fails at startup**, not on the first request.
- **A longer message is not an unsanitised one.** `maxMessageLength` and
  `max_message_length` change the length only: control characters are still
  stripped, a crash is still the fixed 500 and a non-public 5xx message is
  still never shown. Never put a path, a query or a traceback in a public
  sentence on the strength of a raised limit.
- **`bodyTooLargeMessage` is shown as written and is not translated.** A
  multilingual app should leave it out: clients build the generated sentence from
  `limit`, so they can translate it.
- **Do not write a number in `bodyTooLargeMessage`.** It can drift from
  `maxBodyBytes`, and a route or profile that sets only its own `maxBodyBytes`
  still inherits the app's message.
- **`@guard.guard(...)` replaces a route's `routes` entry whole.** A message set
  by route name does not reach a route that declares its own limits.
- `trust_incoming_request_id=True` only behind a proxy that sets the header.
- Python's `json.loads` accepts `NaN` and `Infinity`; the guard refuses them
  (`not_finite`) while `finiteNumbers` is on.
