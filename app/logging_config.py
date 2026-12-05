import json
import logging
import re
from datetime import datetime, timezone

SENSITIVE_KEYS = {
    "password", "authorization", "cookie", "set-cookie", "token",
    "access_token", "refresh_token", "secret", "api_key", "card_number",
}


def redact(data):
    if isinstance(data, dict):
        return {k: "[REDACTED]" if str(k).lower() in SENSITIVE_KEYS else redact(v)
                for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [redact(v) for v in data]
    return data


# Safety net for FREE TEXT (the message and exception text), where dict-key redaction
# can't help. Best effort: the real rule is still "never log secrets in the first place".
SECRET_PATTERNS = [
    (re.compile(r"(?i)(input_value=)(['\"]).*?\2"), r"\1[REDACTED]"),   # pydantic error text
    (re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[\w-]*\.[\w-]*\.[\w-]*"), "[REDACTED_JWT]"),
    # key=value, key: value, "key": "value", key value  (also refresh_token, x-api-key, ...)
    (re.compile(r"(?i)([\w-]*(?:password|passwd|secret|token|api[_-]?key|authorization))"
                r"(['\"]?\s*[=:]\s*|\s+)(['\"]?)[^\s'\",}]+\3"), r"\1\2\3[REDACTED]\3"),
]


def scrub(text: str) -> str:
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class JsonFormatter(logging.Formatter):
    """One JSON object per line: newlines in user input can't forge log entries."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": scrub(record.getMessage()),
        }
        event = getattr(record, "event", None)
        if isinstance(event, dict):
            entry.update(redact(event))
        if record.exc_info:
            entry["exc"] = scrub(self.formatException(record.exc_info))
        return json.dumps(entry, default=str)


audit_log = logging.getLogger("audit")


def audit(action: str, *, outcome: str, user_id: int | None = None,
          ip: str | None = None, **details) -> None:
    """Security-relevant events: who did what, from where, and did it work."""
    audit_log.info(action, extra={"event": {
        "action": action, "outcome": outcome, "user_id": user_id, "ip": ip, **details}})


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
