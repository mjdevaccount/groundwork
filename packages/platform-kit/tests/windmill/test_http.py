"""`_http.Endpoint`: the ONE constructor check the reader and the writer share."""

from __future__ import annotations

import pytest

from platform_kit.windmill._http import Endpoint
from platform_kit.windmill.client import WindmillEngine
from platform_kit.windmill.write import WindmillWriter

from .fake_server import TOKEN, WS

BAD = [
    ("ftp://x", WS, {}),
    ("http://", WS, {}),
    ("http://x", "", {}),
    ("http://x", WS, {"retries": -1}),
    ("http://x", WS, {"timeout_s": 0}),
]


def _engine(base: str, ws: str, **kw: object) -> object:
    return WindmillEngine(base, ws, token_source=lambda: TOKEN, **kw)  # type: ignore[arg-type]


def _writer(base: str, ws: str, **kw: object) -> object:
    return WindmillWriter(base, ws, token_source=lambda: TOKEN, audit=object(), **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize("build", [_engine, _writer], ids=["reader", "writer"])
@pytest.mark.parametrize(("base", "ws", "kw"), BAD)
def test_a_bad_construction_is_refused_by_both(build: object, base: str, ws: str, kw: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="must"):
        build(base, ws, **kw)  # type: ignore[operator]


def test_the_endpoint_carries_the_api_prefix_and_the_quoted_workspace() -> None:
    ep = Endpoint(
        "http://wm.example.invalid:8000/",
        "a b",
        lambda: TOKEN,
        1.0,
        0,
        0.0,
        lambda _s: None,
    )
    assert ep.api == "http://wm.example.invalid:8000/api"
    assert ep.ws == "http://wm.example.invalid:8000/api/w/a%20b"
