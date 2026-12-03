"""The Telegram channel reader: a session Telegram no longer honours RAISES, it never reads as quiet.

No network: a fake client stands in for `telethon.TelegramClient` (the `ChannelClient` slice), and
the mid-read refusals are Telethon's REAL error classes, so the mapping is pinned against the
library's own hierarchy, not a copy of it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from telethon import errors

from content_data.sources import telegram
from content_data.sources.telegram import ChannelMessage, TelegramNotAuthorized, fetch_since, read_channel
from content_data_tests._fakes import sink

T0 = dt.datetime(2026, 1, 5, 12, 0, tzinfo=dt.UTC)


@dataclass
class _Msg:
    id: int
    date: dt.datetime | None
    message: str | None


class FakeClient:
    """Records every call; serves `msgs`, then raises `fail` (mid-read) when set."""

    def __init__(
        self, msgs: list[_Msg] | None = None, *, authorized: bool = True, fail: BaseException | None = None
    ) -> None:
        self.msgs = list(msgs or [])
        self.authorized = authorized
        self.fail = fail
        self.calls: list[tuple[str, Any]] = []

    async def connect(self) -> None:
        self.calls.append(("connect", None))

    async def is_user_authorized(self) -> bool:
        self.calls.append(("is_user_authorized", None))
        return self.authorized

    async def _iter(self) -> AsyncIterator[Any]:
        for m in self.msgs:
            yield m
        if self.fail is not None:
            raise self.fail

    def iter_messages(self, entity: str, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls.append(("iter_messages", (entity, kwargs)))
        return self._iter()

    async def disconnect(self) -> None:
        self.calls.append(("disconnect", None))

    @property
    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


async def _read(client: FakeClient, **kw: Any) -> list[ChannelMessage]:
    args: dict[str, Any] = {"channel": "somechannel", "min_id": 0, "since": None, "limit": 10} | kw
    return await read_channel(client, **args)


async def test_reads_text_posts_oldest_first_and_counts_the_textless() -> None:
    client = FakeClient(
        [
            _Msg(1, T0, " first \n line two "),
            _Msg(2, T0, None),
            _Msg(3, T0, "  "),
            _Msg(4, None, "no date"),
            _Msg(5, T0 + dt.timedelta(minutes=1), "second"),
        ]
    )
    with sink() as s:
        out = await _read(client)
    assert out == [
        ChannelMessage(1, T0, "first \n line two"),
        ChannelMessage(5, T0 + dt.timedelta(minutes=1), "second"),
    ]
    assert s.attrs == {"telegram_fetched": 2, "telegram_textless": 3}
    assert client.names == ["connect", "is_user_authorized", "iter_messages", "disconnect"]


async def test_min_id_wins_over_since() -> None:
    client = FakeClient()
    await _read(client, min_id=41, since=T0, limit=7)
    assert client.calls[2] == ("iter_messages", ("somechannel", {"reverse": True, "limit": 7, "min_id": 41}))


async def test_since_is_an_offset_date_read_forwards() -> None:
    client = FakeClient()
    await _read(client, since=T0)
    assert client.calls[2][1][1] == {"reverse": True, "limit": 10, "offset_date": T0}


async def test_no_cursor_reads_the_oldest_limit() -> None:
    client = FakeClient()
    await _read(client)
    assert client.calls[2][1][1] == {"reverse": True, "limit": 10}


async def test_an_unauthorised_session_raises_and_still_disconnects() -> None:
    client = FakeClient([_Msg(1, T0, "never read")], authorized=False)
    with pytest.raises(TelegramNotAuthorized, match="not authorised"):
        await _read(client)
    assert client.names == ["connect", "is_user_authorized", "disconnect"]


@pytest.mark.parametrize(
    "err",
    [errors.SessionRevokedError, errors.AuthKeyUnregisteredError, errors.AuthKeyDuplicatedError],
    ids=lambda e: e.__name__,
)
async def test_a_session_refused_mid_read_raises_not_authorised(err: type[errors.RPCError]) -> None:
    client = FakeClient([_Msg(1, T0, "landed before the refusal")], fail=err(request=None))
    with sink() as s, pytest.raises(TelegramNotAuthorized, match=err.__name__) as info:
        await _read(client)
    assert isinstance(info.value.__cause__, err)
    assert s.attrs == {}  # a refused read reports no partial count: the raise is the record
    assert client.names[-1] == "disconnect"


async def test_any_other_error_propagates_as_raised() -> None:
    client = FakeClient(fail=errors.FloodWaitError(request=None, capture=30))
    with pytest.raises(errors.FloodWaitError):
        await _read(client)
    assert client.names[-1] == "disconnect"


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"channel": ""}, "channel is required"),
        ({"limit": 0}, "limit must be at least 1"),
        ({"since": dt.datetime(2026, 1, 5, 12, 0)}, "timezone"),  # noqa: DTZ001 -- the naive value refused
    ],
)
async def test_bad_arguments_are_refused_before_connecting(kw: dict[str, Any], match: str) -> None:
    client = FakeClient()
    with pytest.raises(ValueError, match=match):
        await _read(client, **kw)
    assert client.calls == []


@pytest.mark.parametrize("missing", ["api_id", "api_hash", "session"])
async def test_an_empty_credential_raises_before_any_client_exists(missing: str) -> None:
    creds: dict[str, Any] = {"api_id": 123, "api_hash": "hash", "session": "sess"} | {
        missing: 0 if missing == "api_id" else ""
    }

    def factory(**_: Any) -> FakeClient:
        raise AssertionError("no client may be built")

    with pytest.raises(TelegramNotAuthorized, match="required"):
        await fetch_since(**creds, channel="c", min_id=0, since=None, limit=1, client_factory=factory)


async def test_fetch_since_hands_the_credentials_to_the_factory() -> None:
    seen: dict[str, Any] = {}
    client = FakeClient([_Msg(9, T0, "hello")])

    def factory(**kw: Any) -> FakeClient:
        seen.update(kw)
        return client

    out = await fetch_since(
        api_id=123, api_hash="hash", session="sess", channel="c", min_id=8, since=None, limit=5, client_factory=factory
    )
    assert out == [ChannelMessage(9, T0, "hello")]
    assert seen == {"api_id": 123, "api_hash": "hash", "session": "sess"}


async def test_the_default_client_is_telethon_over_a_string_session() -> None:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = telegram.telethon_client(api_id=1, api_hash="0" * 32, session="")  # an empty session: no login
    assert isinstance(client, TelegramClient)
    assert isinstance(client.session, StringSession)
    assert client.is_connected() is False  # building one opens nothing


def test_session_refused_is_telethons_401_and_406_families() -> None:
    assert telegram.session_refused() == (errors.UnauthorizedError, errors.AuthKeyError)
