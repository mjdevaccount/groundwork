"""A public Telegram channel, read as a logged-in user over MTProto (Telethon) -- read-only.

WHY MTPROTO, not the web preview (`t.me/s/<channel>`): a channel's owner can switch its web preview
off, and the page then answers 302 to every scraper, which sees nothing and cannot say why. MTProto
reads the channel as a member would; no preview switch reaches it. Telethon is the maintained
asyncio MTProto client; this module wires its `StringSession` and `iter_messages` into one call.

THE SESSION is a Telethon `StringSession` made ONCE by an interactive login the host runs (a human
types the phone number and the login code). This module never logs in: it reconnects with the
session it is handed. Where the api id, the api hash, the session and the channel name live is the
host's business; every one is an argument.

THE FAILURE THAT MUST NEVER READ AS "NO NEW MESSAGES": a session Telegram no longer honours. It
RAISES `TelegramNotAuthorized` in every shape it arrives in -- a credential not supplied,
`is_user_authorized()` answering False on connect, or Telegram refusing the session MID-READ (the
401 family: AUTH_KEY_UNREGISTERED, SESSION_REVOKED, SESSION_EXPIRED, USER_DEACTIVATED, ...; and 406
AUTH_KEY_DUPLICATED, a session used from two places that Telegram then drops). An empty list means
the channel had nothing past the cursor, never that nothing could be read. Every other error
(network, flood wait) propagates as Telethon raised it. Counting the raise is the host's: it lands
on the host's run record (a failed heartbeat, a failed job), whatever the host calls that.

Posts skipped because they carry no text (a bare photo, a service message) are COUNTED, not
dropped silently: `content_data.observe.note(telegram_fetched=, telegram_textless=)` on the host's
unit of work.

Telethon is imported inside functions, so importing this module costs nothing; calling it needs the
`telegram` extra.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from content_data import observe


class TelegramNotAuthorized(RuntimeError):
    """The session is missing, revoked or expired: a human must log in again."""


@dataclass(frozen=True, slots=True)
class ChannelMessage:
    """One text post of a channel."""

    id: int
    date: dt.datetime  # tz-aware UTC (Telethon hands back aware datetimes)
    text: str


class ChannelClient(Protocol):
    """The slice of `telethon.TelegramClient` the reader calls (a test hands in a fake)."""

    async def connect(self) -> None:
        """Open the connection; logs nothing in."""
        ...

    async def is_user_authorized(self) -> bool:
        """Whether the session is a logged-in user Telegram still honours."""
        ...

    def iter_messages(self, entity: str, **kwargs: Any) -> AsyncIterator[Any]:
        """The channel's messages, Telethon `Message` objects (`.id`, `.date`, `.message`)."""
        ...

    async def disconnect(self) -> None:
        """Close the connection."""
        ...


#: Built from (api_id=, api_hash=, session=): the default is `telethon_client`.
ClientFactory = Callable[..., ChannelClient]


def telethon_client(*, api_id: int, api_hash: str, session: str) -> ChannelClient:
    """A Telethon client over a `StringSession`: no update stream, two connection and request retries."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client: ChannelClient = TelegramClient(
        StringSession(session),
        api_id,
        api_hash,
        receive_updates=False,
        connection_retries=2,
        request_retries=2,
    )
    return client


def session_refused() -> tuple[type[BaseException], ...]:
    """Telethon's errors that mean the SESSION is gone (401 family, 406 AuthKeyError), not the read."""
    from telethon import errors

    return (errors.UnauthorizedError, errors.AuthKeyError)


async def read_channel(
    client: ChannelClient, *, channel: str, min_id: int, since: dt.datetime | None, limit: int
) -> list[ChannelMessage]:
    """Messages of `channel` OLDEST first, over an unconnected `client`: ids > `min_id` when
    `min_id` > 0, else those posted after `since` (tz-aware), else the oldest `limit`. Text-less
    posts are skipped and counted. At most `limit`. Connects, and disconnects whatever happens."""
    if not channel:
        raise ValueError("channel is required")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    if since is not None and since.utcoffset() is None:
        raise ValueError("since must carry a timezone")
    kw: dict[str, Any] = {"reverse": True, "limit": limit}
    if min_id > 0:
        kw["min_id"] = min_id
    elif since is not None:
        kw["offset_date"] = since  # with reverse=True: messages AFTER this date
    refused = session_refused()
    await client.connect()
    try:
        out: list[ChannelMessage] = []
        textless = 0
        try:
            if not await client.is_user_authorized():
                raise TelegramNotAuthorized("the Telegram session is not authorised (revoked or expired)")
            async for m in client.iter_messages(channel, **kw):
                text = (m.message or "").strip()
                if text and m.date is not None:
                    out.append(ChannelMessage(id=int(m.id), date=m.date, text=text))
                else:
                    textless += 1
        except refused as exc:
            raise TelegramNotAuthorized(
                f"Telegram refused the session mid-read ({type(exc).__name__}): it is not authorised"
            ) from exc
        observe.note(telegram_fetched=len(out), telegram_textless=textless)
        return out
    finally:
        await client.disconnect()


async def fetch_since(
    *,
    api_id: int,
    api_hash: str,
    session: str,
    channel: str,
    min_id: int,
    since: dt.datetime | None,
    limit: int,
    client_factory: ClientFactory | None = None,
) -> list[ChannelMessage]:
    """`read_channel` over a client built from the credentials (`telethon_client` by default).
    An empty credential raises `TelegramNotAuthorized` before any connection is opened."""
    if not (api_id and api_hash and session):
        raise TelegramNotAuthorized("api_id, api_hash and session are all required: one is empty")
    factory = client_factory or telethon_client
    client = factory(api_id=api_id, api_hash=api_hash, session=session)
    return await read_channel(client, channel=channel, min_id=min_id, since=since, limit=limit)


__all__ = [
    "ChannelClient",
    "ChannelMessage",
    "ClientFactory",
    "TelegramNotAuthorized",
    "fetch_since",
    "read_channel",
    "session_refused",
    "telethon_client",
]
