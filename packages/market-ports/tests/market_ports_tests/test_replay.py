from __future__ import annotations

from decimal import Decimal

import httpx

from market_ports.testing import replay_client


async def test_unknown_routes_answer_404_and_bodies_keep_their_digits() -> None:
    client, rec = replay_client({("GET", "/q"): {"px": Decimal("10.05"), "n": [Decimal("1.5")]}})
    async with client:
        missing = await client.get("https://v.invalid/nope")
        assert missing.status_code == 404
        body = await client.get("https://v.invalid/q")
    assert body.content == b'{"px": 10.05, "n": [1.5]}'
    assert [r.url.path for r in rec.requests] == ["/nope", "/q"]


async def test_callable_answers_see_the_request() -> None:
    client, _ = replay_client({("GET", "/echo"): lambda req: httpx.Response(200, json={"q": req.url.params["a"]})})
    async with client:
        assert (await client.get("https://v.invalid/echo", params={"a": "1"})).json() == {"q": "1"}
