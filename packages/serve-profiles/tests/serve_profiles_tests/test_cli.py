"""Every subcommand and every exit code: 0 clean, 1 findings, 2 could not look."""

from __future__ import annotations

import io
import sys
from typing import TYPE_CHECKING

import pytest

from serve_profiles import cli, router, smoke
from serve_profiles.fetch import FetchError
from serve_profiles.smoke import Completion, SmokeFailed

from ._fakes import BUNDLED, FakeUpstream, bundled_text, consistent_upstream

if TYPE_CHECKING:
    from pathlib import Path

HOST = ["--models-dir", "/srv/llm/models", "--server", "/srv/llm/bin/llama-server"]


def test_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["list"]) == 0
    assert capsys.readouterr().out.split() == [BUNDLED]


def test_validate_the_default_and_a_named_profile(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["validate"]) == 0
    assert cli.main(["validate", "--profile", BUNDLED]) == 0
    assert "OK -- 16gb-blackwell is valid" in capsys.readouterr().out


def test_validate_a_file_with_findings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "p.toml"
    f.write_text(bundled_text().replace('cuda = "13.5"', 'cuda = "13.2"'), encoding="utf-8")
    assert cli.main(["validate", "--profile", str(f)]) == 1
    out = capsys.readouterr().out
    assert "FINDING cuda=13.2 is known bad" in out and "1 finding(s)" in out


def test_an_invalid_manifest_is_a_finding(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "p.toml"
    f.write_text("profile_format = 1\n", encoding="utf-8")
    assert cli.main(["check", "--profile", str(f)]) == 1
    assert "the manifest is not valid" in capsys.readouterr().out


@pytest.mark.parametrize("spec", ["no-such-profile", "missing.toml"])
def test_a_profile_that_cannot_be_read_is_could_not_look(spec: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["validate", "--profile", spec]) == 2
    assert "DID NOT FINISH LOOKING (could not look)" in capsys.readouterr().err


def test_no_default_when_more_than_one_profile_ships(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "bundled", lambda: {"a": "", "b": ""})
    assert cli.main(["validate"]) == 2
    assert "name a profile" in capsys.readouterr().err


def test_check(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check"], upstream=consistent_upstream()) == 0
    assert "v1.1.1 is stable, ships b12977, builds CUDA 13.5" in capsys.readouterr().out
    up = consistent_upstream()
    del up.releases[("mostlygeek/llama-swap", "v280")]
    assert cli.main(["check"], upstream=up) == 1
    assert cli.main(["check"], upstream=FakeUpstream(fail=True)) == 2


def test_check_defaults_to_github(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[object] = []

    def offline() -> FakeUpstream:
        made.append(1)
        return FakeUpstream(fail=True)

    monkeypatch.setattr(cli, "GitHub", offline)
    assert cli.main(["check"]) == 2
    assert made == [1]


def test_render_to_stdout_and_to_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["render", "--target", "presets", *HOST]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("; Rendered by serve-profiles") and "presets from 16gb-blackwell (unproven)" in err
    dest = tmp_path / "config.yaml"
    assert (
        cli.main(["render", "--target", "llama-swap", *HOST, "--logs-dir", "/l", "--port", "5800", "--out", str(dest)])
        == 0
    )
    assert b"\r\n" not in dest.read_bytes() and b"startPort: 5800" in dest.read_bytes()


def test_render_to_an_unwritable_file_is_could_not_look(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["render", "--target", "presets", *HOST, "--out", str(tmp_path / "absent" / "p.ini")]) == 2
    assert "--out" in capsys.readouterr().err


def test_render_with_bad_host_values_is_could_not_look(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["render", "--target", "llama-swap", "--models-dir", "/m"]) == 2
    assert "server binary" in capsys.readouterr().err
    assert cli.main(["render", "--target", "presets", "--models-dir", "/m m"]) == 2


def test_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(smoke, "runner_platform", lambda: "ubuntu-x64")
    monkeypatch.setattr(smoke, "run", lambda p, up, cache, plat: Completion("Hello", 4, 6, 3))
    assert cli.main(["smoke", "--cache", str(tmp_path)], upstream=FakeUpstream()) == 0
    assert "OK -- 4 token(s), 3/6 drafted tokens accepted: 'Hello'" in capsys.readouterr().out
    monkeypatch.setattr(smoke, "run", lambda p, up, cache, plat: Completion("Hello", 4, None, None))
    assert cli.main(["smoke", "--cache", str(tmp_path)], upstream=FakeUpstream()) == 0
    assert "OK -- 4 token(s): 'Hello'" in capsys.readouterr().out


def test_a_smoke_that_failed_is_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failed(*a: object) -> Completion:
        raise SmokeFailed("the server exited with code 1 before it was ready")

    monkeypatch.setattr(smoke, "runner_platform", lambda: "win-x64")
    monkeypatch.setattr(smoke, "run", failed)
    assert cli.main(["smoke", "--cache", str(tmp_path)], upstream=FakeUpstream()) == 1
    assert "smoke: FAILED -- the server exited" in capsys.readouterr().out


def test_a_smoke_that_cannot_download_is_could_not_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def offline(*a: object) -> Completion:
        raise FetchError("download https://example.invalid/x failed: offline")

    monkeypatch.setattr(smoke, "runner_platform", lambda: "win-x64")
    monkeypatch.setattr(smoke, "run", offline)
    assert cli.main(["smoke", "--cache", str(tmp_path)], upstream=FakeUpstream()) == 2
    assert "could not look" in capsys.readouterr().err


def test_a_machine_with_no_upstream_build_is_could_not_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(smoke, "runner_platform", lambda: None)
    assert cli.main(["smoke", "--cache", str(tmp_path)], upstream=FakeUpstream()) == 2
    assert "no upstream build for this machine" in capsys.readouterr().err


@pytest.mark.parametrize("case", [(0, 0, "OK"), (1, 1, "REJECTED"), (137, 2, "could not look")])
def test_swap_validate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: tuple[int, int, str]
) -> None:
    code, rc, word = case
    monkeypatch.setattr(smoke, "runner_platform", lambda: "ubuntu-x64")
    monkeypatch.setattr(smoke, "swap_validate", lambda p, up, cache, plat, cfg: (code, "llama-swap said so"))
    argv = ["swap-validate", "--cache", str(tmp_path), "--config", str(tmp_path / "c.yaml")]
    assert cli.main(argv, upstream=FakeUpstream()) == rc
    got = capsys.readouterr()
    assert "llama-swap said so" in got.out and word in got.out + got.err


def test_render_with_host_aliases(capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["render", "--target", "presets", *HOST, "--alias", "qwen3.5-9b=chat-a", "--alias", "qwen3.5-9b=chat-b,x:1"]
    assert cli.main(argv) == 0
    assert "alias = qwen3.5,chat-a,chat-b,x:1\n" in capsys.readouterr().out


@pytest.mark.parametrize("spec", ["qwen3.5-9b", "=a", "qwen3.5-9b=", "nope=a"])
def test_render_with_a_bad_alias_is_could_not_look(spec: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["render", "--target", "presets", *HOST, "--alias", spec]) == 2
    assert "could not look" in capsys.readouterr().err


def test_render_to_stdout_is_utf8_with_lf(capfdbinary: pytest.CaptureFixture[bytes]) -> None:
    assert cli.main(["render", "--target", "llama-swap", *HOST]) == 0
    out = capfdbinary.readouterr().out
    assert out.startswith(b"# Rendered by serve-profiles") and b"\r\n" not in out


@pytest.mark.parametrize("case", [([], 0, "OK -- llama.cpp b12977 lists every model"), (["gone"], 1, "FINDING gone")])
def test_presets_validate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[list[str], int, str],
) -> None:
    found, rc, word = case
    monkeypatch.setattr(smoke, "runner_platform", lambda: "ubuntu-x64")
    monkeypatch.setattr(router, "check", lambda p, up, cache, plat, ini: found)
    argv = ["presets-validate", "--cache", str(tmp_path), "--presets", str(tmp_path / "p.ini")]
    assert cli.main(argv, upstream=FakeUpstream()) == rc
    assert word in capsys.readouterr().out


def test_presets_validate_could_not_look(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["presets-validate", "--cache", str(tmp_path), "--presets", str(tmp_path / "absent.ini")]
    assert cli.main(argv, upstream=FakeUpstream()) == 2
    assert "no presets file" in capsys.readouterr().err


def test_a_reply_the_console_cannot_encode_does_not_crash_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows CI: stdout is cp1252, and a model reply holding a character outside it raised
    # UnicodeEncodeError after the smoke had passed. main() makes the streams escape instead.

    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", console)
    with pytest.raises(UnicodeEncodeError):  # the failure, proven on the unconfigured stream
        print("→ 中")
    console.seek(0)
    console.truncate()
    assert cli.main(["list"], upstream=FakeUpstream()) == 0
    print("reply: → 中")
    console.flush()
    assert b"reply: \\u2192 \\u4e2d" in raw.getvalue()


def test_a_stream_without_reconfigure_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # A replaced stream (a test capture, an embedding host) may have no reconfigure(): main()
    # must skip it and still run, not raise AttributeError before parsing its arguments.
    out = io.StringIO()
    assert not hasattr(out, "reconfigure")
    monkeypatch.setattr(sys, "stdout", out)
    assert cli.main(["list"], upstream=FakeUpstream()) == 0
    assert out.getvalue().strip()
