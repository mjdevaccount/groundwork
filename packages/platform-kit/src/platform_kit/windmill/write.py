"""`WindmillWriter`: the changes a caller makes to a Windmill workspace's live state, each audited.

Stdlib only, over the same HTTP path as the reader (`_http`: the token read per request and never
in an error, no redirect followed, every failure one `EngineBlind` reason). Kept apart from
`WindmillEngine` on purpose: a reader cannot write, and a writer cannot be built without an
`AuditSink`.

    writer = WindmillWriter("http://127.0.0.1:8000", "demo", token_source=read_token, audit=sink)
    writer.set_variable(path, value)   # variables/update/{path}: the value only

Every write is `audit.before(intent)` -> the request -> `audit.after(intent, error)`. A sink that
refuses `before` stops the write; the intent carries the new value's digest, never the value. A
write is retried on a status in `RETRY_STATUSES` only: setting a variable to a value is idempotent.

`set_variable` sends `{"value": ...}` and nothing else, so the variable's other fields (its secret
flag, its description, its permissions) are left as they are: server 1.890's `update_variable`
(windmill-store `variables.rs`) updates only the fields the body names, keeps the stored secret
flag when the body omits it, and encrypts the new value when that flag is set. A variable that does
not exist is `not_found` (the server's `not_found_if_none`): this verb never creates one.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

from ..jobs import AuditSink, EngineBlind, WriteIntent, value_digest
from ._http import Sender, request, urllib_send

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["WindmillWriter"]


class WindmillWriter:
    """Audited writes to one Windmill workspace. See the module docstring."""

    def __init__(
        self,
        base_url: str,
        workspace: str,
        *,
        token_source: Callable[[], str],
        audit: AuditSink,
        timeout_s: float = 30.0,
        retries: int = 2,
        backoff_s: float = 0.5,
        send: Sender = urllib_send,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"base_url {base_url!r} must be an http(s) URL with a host")
        if not workspace:
            raise ValueError("workspace must be named")
        if retries < 0 or timeout_s <= 0:
            raise ValueError("retries must be >= 0 and timeout_s > 0")
        self._ws = f"{base_url.rstrip('/')}/api/w/{quote(workspace, safe='')}"
        self._token_source = token_source
        self._audit = audit
        self._timeout_s = timeout_s
        self._retries = retries
        self._backoff_s = backoff_s
        self._send = send
        self._sleep = sleep
        self._clock = clock

    def _write(self, intent: WriteIntent, url: str, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._audit.before(intent)
        error: EngineBlind | None = None
        try:
            request(
                lambda headers: self._send("POST", url, headers, body, self._timeout_s),
                token_source=self._token_source,
                retries=self._retries,
                backoff_s=self._backoff_s,
                sleep=self._sleep,
                headers={"Content-Type": "application/json"},
            )
        except EngineBlind as e:
            error = e
        self._audit.after(intent, error)
        if error is not None:
            raise error

    def set_variable(self, path: str, value: str) -> None:
        """Set an existing workspace variable's value (`variables/update/{path}`). Raises
        `EngineBlind` when the write did not land (`not_found`: no such variable)."""
        if not path:
            raise ValueError("path must be named")
        intent = WriteIntent("set_variable", path, self._clock(), value_digest(value))
        self._write(intent, f"{self._ws}/variables/update/{quote(path, safe='/')}", {"value": value})
