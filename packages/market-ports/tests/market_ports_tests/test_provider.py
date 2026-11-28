from __future__ import annotations

from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from pyrate_limiter import Duration, Rate

from market_ports import (
    Capability,
    CapabilityMissing,
    InvalidCredential,
    MissingCredential,
    Provider,
    RetryPolicy,
)
from market_ports.http import MAX_BODY_BYTES
from market_ports_tests.toy.adapter import TOY, ToyQuotes


def test_provider_declares_what_it_has() -> None:
    assert set(TOY.has) == {Capability.QUOTES, Capability.BARS_DAILY}
    assert isinstance(TOY.fetcher(Capability.QUOTES), ToyQuotes)
    with pytest.raises(CapabilityMissing, match="toy does not serve option_chain"):
        TOY.fetcher(Capability.OPTION_CHAIN)


def test_has_is_read_only() -> None:
    with pytest.raises(TypeError):
        TOY.has[Capability.INSTRUMENTS] = ToyQuotes()  # type: ignore[index]


@pytest.mark.parametrize("name", ["", "Toy", "1toy", "to-y"])
def test_names_are_lowercase_identifiers(name: str) -> None:
    with pytest.raises(ValueError, match="must match"):
        Provider(name=name)


def test_has_is_checked() -> None:
    with pytest.raises(ValueError, match="not a Capability"):
        Provider(name="p", has={"quotes": ToyQuotes()})  # type: ignore[dict-item]
    with pytest.raises(TypeError, match="not a Fetcher"):
        Provider(name="p", has={Capability.QUOTES: object()})  # type: ignore[dict-item]


def test_bind_requires_every_credential() -> None:
    with pytest.raises(MissingCredential, match="token"):
        TOY.bind()
    with pytest.raises(MissingCredential, match="token"):
        TOY.bind(credentials={"token": "   "})
    bound = TOY.bind(credentials={"token": SecretStr(" abc ")}, client=httpx.AsyncClient())
    assert bound.context.credential("token") == "abc"
    assert "abc" not in repr(bound.context.credentials)


SECRET = "s3cr3t"


@pytest.mark.parametrize(
    "value",
    [
        SECRET + chr(13) + chr(10) + "x",
        SECRET + chr(10) + "x",
        f"{SECRET} x",
        SECRET + chr(9) + "x",
        SECRET + chr(0) + "x",
        SECRET + chr(0x200B) + "x",
        SecretStr(SECRET + chr(10) + "x"),
        chr(0x201C) + SECRET + chr(0x201D),  # pasted in curly quotes
        SECRET + chr(0xE9),  # an accented letter: printable, not ASCII
        SECRET + chr(0x1F511),  # an emoji
    ],
)
def test_a_credential_that_is_not_printable_ascii_is_refused_by_name(value: object) -> None:
    """An embedded CR/LF reaches h11, whose error quotes the header line (token and all) into
    every retry log; a non-ASCII character fails httpx's header encode with the whole header in
    the error. Refused at bind, naming the credential and never its value."""
    with pytest.raises(InvalidCredential, match="'token' holds whitespace, a control character or a non-ASCII") as info:
        TOY.bind(credentials={"token": value}, client=httpx.AsyncClient())  # type: ignore[dict-item]
    assert SECRET not in str(info.value) and SECRET not in repr(info.value)
    assert isinstance(info.value, MissingCredential)


def test_surrounding_whitespace_is_stripped_not_refused() -> None:
    nl = chr(13) + chr(10)
    bound = TOY.bind(credentials={"token": f"  {SECRET}{nl}"}, client=httpx.AsyncClient())
    assert bound.context.credential("token") == SECRET


async def test_bind_defaults_budget_from_rates_and_owns_its_client() -> None:
    p = Provider(name="p", rates=(Rate(2, Duration.SECOND),), retry=RetryPolicy(attempts=1))
    async with p.bind() as bound:
        assert bound.context.budget is not None
        assert bound.context.retry.attempts == 1
        client = bound.context.client
    assert client.is_closed


async def test_the_body_cap_reaches_the_context_and_must_be_positive() -> None:
    async with Provider(name="p").bind() as bound:
        assert bound.context.max_body == MAX_BODY_BYTES
    async with Provider(name="p", max_body=None).bind() as bound:
        assert bound.context.max_body is None
    with pytest.raises(ValueError, match="max_body must be a positive"):
        Provider(name="p", max_body=0)


async def test_a_supplied_client_is_left_open() -> None:
    client = httpx.AsyncClient()
    async with TOY.bind(credentials={"token": "x"}, client=client) as bound:
        assert bound.context.budget is None
        assert bound.serves(Capability.QUOTES) and not bound.serves(Capability.OPTION_CHAIN)
    assert not client.is_closed
    await client.aclose()


def test_bound_stream_refuses_a_non_streaming_fetcher(clock: Any) -> None:
    bound = TOY.bind(credentials={"token": "x"}, client=httpx.AsyncClient())
    with pytest.raises(NotImplementedError):
        bound.stream(Capability.QUOTES, {"symbols": ["A"]})
