"""Logging: one JSON object per line (LOG_FORMAT=json, the default) or plain text (LOG_FORMAT=text).

JSON lines can be searched and counted by any log tool without regexes. Secrets are removed before a line is written:
Telegram bot tokens (they appear in httpx URLs) and Groq keys.
"""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone

_REDACT = [
    (re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{20,}"), "bot<redacted>"),
    (re.compile(r"gsk_[A-Za-z0-9]{10,}"), "gsk_<redacted>"),
]
_SKIP = set(vars(logging.LogRecord("x", 0, "x", 0, "", None, None))) | {"message", "asctime", "taskName", "color_message"}


def redact(text: str) -> str:
    for rx, repl in _REDACT:
        text = rx.sub(repl, text)
    return text


class JsonFormatter(logging.Formatter):
    """{"ts": ..., "level": ..., "logger": ..., "msg": ..., plus any extra={...} fields, "exc": ... on errors}"""

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key not in _SKIP and not key.startswith("_"):
                out[key] = value if isinstance(value, (str, int, float, bool, type(None))) else redact(str(value))
        if record.exc_info:
            out["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(out, ensure_ascii=False, default=str)


class RedactingText(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure(fmt: str = "json", level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt == "json" else RedactingText("%(asctime)s %(name)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore"):  # their INFO lines contain the bot token in the URL
        logging.getLogger(noisy).setLevel(logging.WARNING)
