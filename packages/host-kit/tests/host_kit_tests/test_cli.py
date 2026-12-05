from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from typing import TYPE_CHECKING

from host_kit import cli

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

NL = chr(10)
CFG = NL.join(
    [
        'pin = "1.2.3"',
        "[[vendor]]",
        'dest = "s"',
        'files = ["lib-env.sh"]',
        'tokens = { HOST_KIT_ENV_FILE = "X_ENV" }',
        "",
    ]
)


def _cfg(tmp: Path) -> Path:
    p = tmp / "host-kit.toml"
    p.write_text(CFG, encoding="utf-8")
    return p


def test_write_then_check_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    c = str(_cfg(tmp_path))
    assert cli.main(["vendor", "--write", "--config", c], version="1.2.3") == 0
    assert cli.main(["vendor", "--check", "--config", c], version="1.2.3") == 0
    assert "OK -- 1 vendored file(s) match host-kit 1.2.3" in capsys.readouterr().out


def test_a_drifted_copy_is_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    c = str(_cfg(tmp_path))
    cli.main(["vendor", "--write", "--config", c, "--root", str(tmp_path)], version="1.2.3")
    (tmp_path / "s" / "lib-env.sh").write_text("edited" + NL, encoding="utf-8")
    assert cli.main(["vendor", "--check", "--config", c], version="1.2.3") == 1
    out = capsys.readouterr().out
    assert "VENDOR s/lib-env.sh is not host-kit 1.2.3's lib-env.sh" in out
    assert "1 of 1 vendored file(s) drifted" in out


def test_cannot_look_is_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    c = str(_cfg(tmp_path))
    assert cli.main(["vendor", "--check", "--config", c], version="0.0.1") == 2
    assert cli.main(["vendor", "--check", "--config", str(tmp_path / "none.toml")], version="1.2.3") == 2
    assert "DID NOT FINISH LOOKING" in capsys.readouterr().err


def test_the_installed_version_is_used_by_default(tmp_path: Path) -> None:
    assert cli.main(["vendor", "--check", "--config", str(_cfg(tmp_path))]) == 2  # installed is not 1.2.3


def test_an_io_error_is_exit_2_never_drift(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    c = str(_cfg(tmp_path))
    (tmp_path / "s").write_text("a file where the dest directory goes", encoding="utf-8")
    assert cli.main(["vendor", "--write", "--config", c], version="1.2.3") == 2
    assert "DID NOT FINISH LOOKING" in capsys.readouterr().err


def test_no_installed_kit_is_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def gone(_name: str) -> str:
        raise PackageNotFoundError(_name)

    monkeypatch.setattr(cli, "_dist_version", gone)
    assert cli.main(["vendor", "--check", "--config", str(_cfg(tmp_path))]) == 2
    assert "PackageNotFoundError" in capsys.readouterr().err
