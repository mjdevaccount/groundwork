"""Credentials a vendor takes in the query string: added on the wire, never on the logged URL.

Some vendors accept a key ONLY as a query parameter. Put on the request URL, it reaches httpx's
own INFO line (`HTTP Request: GET <full url>`), `response.request.url`, and every exception or
log that quotes either. `QueryCredential` names such a parameter on a `Provider`; at `bind` the
provider's own client gets a `CredentialTransport`, which adds the value to the copy of the
request it hands the network and to nothing the client, its logger or the caller ever sees.

`RedactQueryFilter` is the second line, for a client or a logger this library does not own: a
`logging.Filter` that rewrites `name=value` to `name=REDACTED` for the parameter names it is given.
`redact_http_logs()` installs one on every logger httpx and httpcore write to (`HTTP_LOGGERS`).
A logger's filters see only the records logged ON that logger, never those propagated up from a
child, so a filter on `httpcore` alone would miss `httpcore.http11` (whose DEBUG trace quotes a
response's headers, `Location` included): the filter goes on each leaf.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

__all__ = ["HTTP_LOGGERS", "CredentialTransport", "QueryCredential", "RedactQueryFilter", "redact_http_logs"]

#: Every logger httpx and httpcore write records to. A filter must sit on the logger a record is
#: logged on: one on a parent never sees a child's records.
HTTP_LOGGERS: tuple[str, ...] = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)


@dataclass(frozen=True, slots=True)
class QueryCredential:
    """A credential a vendor reads from the query string.

    Attributes:
        param: the query parameter's name on the wire (`api_key`).
        credential: the provider's credential name holding the value.
        hosts: the hosts it is sent to; a request to any other host (a redirect elsewhere, a
            second vendor on a shared client) goes without it.
    """

    param: str
    credential: str
    hosts: frozenset[str]

    def __post_init__(self) -> None:
        if not self.param or not self.credential or not self.hosts:
            raise ValueError("a QueryCredential needs a param, a credential name and at least one host")


class CredentialTransport(httpx.AsyncBaseTransport):
    """An httpx transport that adds query-string credentials to the request it forwards.

    The request the client built (and logs, and attaches to the response) is never modified: the
    inner transport receives a copy with the parameters added.

    Args:
        inner: the transport that reaches the network.
        credentials: each `QueryCredential` with its value.
    """

    def __init__(
        self, inner: httpx.AsyncBaseTransport, credentials: Iterable[tuple[QueryCredential, SecretStr]]
    ) -> None:
        self._inner = inner
        self._credentials = tuple(credentials)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Forward `request` with the credentials for its host added to the query string."""
        add = {qc.param: value.get_secret_value() for qc, value in self._credentials if request.url.host in qc.hosts}
        if not add:
            return await self._inner.handle_async_request(request)
        wire = httpx.Request(
            request.method,
            request.url.copy_merge_params(add),
            headers=request.headers,
            stream=request.stream,
            extensions=request.extensions,
        )
        return await self._inner.handle_async_request(wire)

    async def aclose(self) -> None:
        """Close the inner transport."""
        await self._inner.aclose()


class RedactQueryFilter(logging.Filter):
    """A logging filter that masks the values of named query parameters in every record.

    The formatted message is rewritten once (`record.msg`, with `record.args` cleared), so a
    handler that formats it later sees `name=REDACTED`.

    Args:
        params: the parameter names to mask (case-insensitive).
    """

    def __init__(self, params: Collection[str]) -> None:
        super().__init__()
        names = "|".join(re.escape(p) for p in sorted(params, key=len, reverse=True))
        self._pattern = re.compile(rf"(?i)(?<![\w-])((?:{names})=)[^&\s\"'#]+") if names else None

    def filter(self, record: logging.LogRecord) -> bool:
        """Mask the record in place; always keep it."""
        if self._pattern is None:
            return True
        message = record.getMessage()
        masked = self._pattern.sub(r"\1REDACTED", message)
        if masked != message:
            record.msg, record.args = masked, None
        return True


def redact_http_logs(
    params: Collection[str] = ("api_key",), loggers: Iterable[str] = HTTP_LOGGERS
) -> RedactQueryFilter:
    """Install one `RedactQueryFilter` on each HTTP client logger; return it (to remove later).

    For an application whose own clients send query-string credentials. A `Provider` bound with
    its own client never puts them on a logged URL in the first place. Each named logger AND every
    child of it that already exists gets the filter, because a filter never sees records
    propagated from a child.
    """
    f = RedactQueryFilter(params)
    names = list(loggers)
    known = [n for n in logging.root.manager.loggerDict if any(n.startswith(f"{p}.") for p in names)]
    for name in dict.fromkeys([*names, *known]):
        logging.getLogger(name).addFilter(f)
    return f
