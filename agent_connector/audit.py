"""Append-only audit log (JSON lines, or in-memory for tests).

Every outward action and approval decision lands here. Secret-looking
keys are redacted recursively before anything is stored, because an
audit log that leaks an API key is worse than no audit log.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

_SECRET_HINTS = ("api_key", "apikey", "token", "password", "secret",
                 "authorization", "credential", "cookie")


def redact(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if any(hint in str(key).lower() for hint in _SECRET_HINTS):
                out[key] = "[redacted]"
            else:
                out[key] = redact(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


class AuditLog:
    def __init__(self, path=None, clock=None):
        self.path = Path(path) if path else None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.events = []
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.events.append(json.loads(line))

    def record(self, event: str, **details) -> dict:
        entry = {
            "at": self.clock().isoformat(),
            "event": event,
            "details": redact(details),
        }
        self.events.append(entry)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def events_named(self, name: str):
        return [e for e in self.events if e["event"] == name]
