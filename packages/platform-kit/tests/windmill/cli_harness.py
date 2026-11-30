"""The shared harness of the CLI tests: the engine flags, a CLI whose engine answers from a `World`
through `FakeWindmill`, and one call of `main` with what it printed."""

from __future__ import annotations

from typing import TYPE_CHECKING

from platform_kit.windmill import __main__ as cli
from platform_kit.windmill.client import WindmillEngine

from .fake_server import TOKEN, WS, FakeWindmill

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

    from platform_kit.testing.jobs import World

ENGINE = ["--base-url", "http://wm.example.invalid", "--workspace", WS, "--token-env", "DEMO_WM_TOKEN"]


def serve(monkeypatch: pytest.MonkeyPatch, world: World) -> World:
    """Point the CLI's engine at `world` and put the token where `ENGINE` says it is."""

    def factory(base_url: str, workspace: str, *, token_source: Callable[[], str]) -> WindmillEngine:
        return WindmillEngine(base_url, workspace, token_source=token_source, transport=FakeWindmill(world))

    monkeypatch.setattr(cli, "WindmillEngine", factory)
    monkeypatch.setenv("DEMO_WM_TOKEN", TOKEN)
    return world


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    """`main(argv)` -> (exit code, stdout, stderr)."""
    rc = cli.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err
