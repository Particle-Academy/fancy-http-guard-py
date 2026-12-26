"""Mutation sweep: weaken one guard at a time and require the suite to notice.

The suite and the implementation were written in one sitting, which is the
easiest way to write tests that assert only what the code already does. Each
mutation below is a mistake a competent port would plausibly make. A mutation
that SURVIVES (the suite still passes) is a gap in the suite.

    python tests/sabotage.py

Each file is restored in a `finally`. The suite's output goes to a file and the
verdict is read from the exit code, never through a pipe.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "fancy_http_guard"

# (name, file, find, replace). `find` must occur exactly once.
MUTATIONS = [
    ("client: shows 5xx fields", "client.py", "sentence, {}, retry_after", "sentence, fields, retry_after"),
    ("client: accepts NaN", "client.py", "parse_constant=_refuse_constant, ", ""),
    ("client: 5,000 digits lose the body", "client.py", ", parse_int=_integer", ""),
    ("client: depth off by one", "client.py", "if depth > max_depth:", "if depth >= max_depth:"),
    ("client: surrogate in a key", "client.py", "if not all(_well_formed(k) for k in x):", "if False:"),
    ("client: counts characters, not bytes", "client.py", 'len(body.encode("utf-8")) > max_bytes', "False"),
    ("client: reads without a bound", "client.py", "min(_READ_CHUNK, cap + 1 - len(data))", "10**6"),
    ("client: true is a count", "client.py", "if type(value) is int and 0", "if isinstance(value, int) and 0"),
    ("client: a RecursionError escapes", "client.py", "except (ValueError, RecursionError):", "except ValueError:"),
    ("client: request id not anchored", "client.py", "_RID.fullmatch(value)", "_RID.match(value)"),
    ("trusts a declared length", "middleware.py", "if int(lengths[0]) > cap:", "if False:"),
    ("no bounded read (trusts the length)", "middleware.py", "if len(buf) > cap:", "if False:"),
    (
        "misses the NaN/Infinity tokens",
        "scan.py",
        'if text.startswith("NaN", i) or text.startswith("Infinity", i) or text.startswith("-Infinity", i):',
        "if False:",
    ),
    ("misses overflow (1e400)", "scan.py", "if not math.isfinite(float(text[start:i])):", "if False:"),
    ("depth off by one", "scan.py", "if len(stack) + 1 > max_depth:", "if len(stack) + 1 >= max_depth:"),
    ("counts arrays only", "scan.py", "if f.count > max_list:", 'if f.kind == "a" and f.count > max_list:'),
    ("trusts any inbound id", "middleware.py", "        if self.trust:\n", "        if True:\n"),
    (
        "echoes a deliberate 5xx message",
        "envelope.py",
        "return envelope(status, code, s.server_sentence(status, retry, rid), rid, rh, retry_after=retry)",
        "return envelope(status, code, message or s.server_sentence(status, retry, rid), rid, rh, retry_after=retry)",
    ),
    (
        "echoes a crash",
        "envelope.py",
        '    log.error("fancy-http-guard: unhandled %s [request %s]", type(exc).__name__, rid, exc_info=exc)\n    return crash(rid, rh)',
        '    return envelope(500, "server_error", str(exc), rid, rh)',
    ),
    ("lets the app forge the request id", "middleware.py", 'if k.lower() != self.rh.encode("latin-1")', "if True"),
    ("scans only a declared JSON type", "middleware.py", "return media is None or media == ", "return media == "),
    (
        "keeps control characters",
        "sentences.py",
        "if cp == 0x20 or cp <= 0x1F or 0x7F <= cp <= 0x9F:",
        "if cp == 0x20:",
    ),
    ("no part-size floor", "settings.py", '"maxPartBytes": max(65_536, 64 * cells),', '"maxPartBytes": 64 * cells,'),
    (
        "lets FastAPI answer an overflow",
        "middleware.py",
        'if overflow["hit"]:\n                    started["replaced"] = True',
        'if False:\n                    started["replaced"] = True',
    ),
    (
        "half-to-even byte rounding",
        "sentences.py",
        "tenths = (n * 10 + unit // 2) // unit",
        "tenths = round(n * 10 / unit)",
    ),
    (
        "echoes holy-sheet's text",
        "envelope.py",
        'return envelope(413, "workbook_too_large", s.workbook_sentence(limit), rid, rh, limit=limit)',
        'return envelope(413, "workbook_too_large", str(exc), rid, rh, limit=limit)',
    ),
    # CC-fancy-0063: the public message length.
    (
        "ignores the maxMessageLength setting",
        "middleware.py",
        'max_message_length=lim["maxMessageLength"]',
        "max_message_length=300",
    ),
    ("no bound on the setting", "settings.py", "if n > MESSAGE_LENGTH_BOUND:", "if False:"),
    (
        "no bound on a per-error override",
        "envelope.py",
        "return max(1, min(int(chosen), MESSAGE_LENGTH_BOUND))",
        "return max(1, int(chosen))",
    ),
    (
        "ignores an item's own maxMessageLength",
        "envelope.py",
        'mx = _length(route, e.get("maxMessageLength"))',
        "mx = route",
    ),
    # The app's own 413 message, one mutation per rule.
    ("ignores bodyTooLargeMessage", "middleware.py", 'own = lim.get("bodyTooLargeMessage")', "own = None"),
    ("does not mark the app's own message", "middleware.py", 'extra["customMessage"] = True', "pass"),
    (
        "sends the app's own message uncleaned",
        "middleware.py",
        'sentence = sanitise(own, lim["maxMessageLength"])',
        "sentence = own",
    ),
    (
        "cuts the app's own message at a fixed 300",
        "middleware.py",
        'sentence = sanitise(own, lim["maxMessageLength"])',
        "sentence = sanitise(own)",
    ),
    (
        "fills a placeholder in the app's own message",
        "middleware.py",
        'sentence = sanitise(own, lim["maxMessageLength"])',
        'sentence = sanitise(own.replace("{max}", str(cap)), lim["maxMessageLength"])',
    ),
    ("accepts a value that is not a string", "settings.py", "if not isinstance(value, str):", "if False:"),
    ("accepts a blank message", "settings.py", "if not sanitise(value):", "if not value:"),
    ("accepts text that cannot be encoded", "settings.py", 'value.encode("utf-8")', "pass"),
    (
        "drops the app's message when a route sets maxBodyBytes",
        "settings.py",
        "            out[key] = _positive(key, value)\n",
        '            out[key] = _positive(key, value)\n            out.pop("bodyTooLargeMessage", None)\n',
    ),
    (
        "lets a route name's entry win over the route's own limits",
        "middleware.py",
        "if isinstance(marker, dict):",
        "if isinstance(marker, dict) and name not in self.routes:",
    ),
    (
        "shows the app's own 413 message on a scan refusal",
        "middleware.py",
        "            return validation(result.items, rid, self.rh)",
        '            return envelope(422, "validation_failed", lim.get("bodyTooLargeMessage") or "x", rid, self.rh, errors=result.items)',
    ),
    (
        "shows the app's own 413 message on a rate limit",
        "middleware.py",
        "            await answer(\n                render(",
        '            if "bodyTooLargeMessage" in lim:\n                await answer(too_large(None))\n                return\n            await answer(\n                render(',
    ),
]


def run_suite() -> int:
    with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as log:
        path = log.name
    with open(path, "w", encoding="utf-8") as out:
        code = subprocess.call(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"],
            cwd=ROOT,
            stdout=out,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    os.unlink(path)
    return code


def main() -> int:
    if run_suite() != 0:
        print("The unmutated suite fails; fix that before reading any mutation result.")
        return 1
    survived = []
    for name, file, find, replace in MUTATIONS:
        target = SRC / file
        original = target.read_bytes()
        text = original.decode("utf-8").replace("\r\n", "\n")  # a Windows checkout has CRLF
        if text.count(find) != 1:
            print(f"STALE  {name}: the text to mutate occurs {text.count(find)} times in {file}")
            survived.append(name)
            continue
        try:
            target.write_bytes(text.replace(find, replace).encode("utf-8"))
            code = run_suite()
        finally:
            target.write_bytes(original)
        verdict = "caught" if code != 0 else "SURVIVED"
        print(f"{verdict:8} {name}")
        if code == 0:
            survived.append(name)
    print(f"\n{len(MUTATIONS) - len(survived)} of {len(MUTATIONS)} mutations caught")
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())
