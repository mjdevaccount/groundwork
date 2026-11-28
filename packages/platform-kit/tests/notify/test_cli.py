"""`platform-kit-notify`: exit 0 clean / 1 findings / 2 BLIND, for every subcommand a consumer runs."""

from __future__ import annotations

import sys

import pytest

from platform_kit.notify import cli
from platform_kit.notify import policy as pol
from platform_kit.notify import publishers as pubs

from .files import CASES, POLICY, PUBLISHERS
from .test_alertmanager import GOOD


@pytest.fixture(autouse=True)
def _configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """The consumer's files through the env vars; the tests of the ABSENT case unset them."""
    monkeypatch.setenv(pol.POLICY_ENV, str(POLICY))
    monkeypatch.setenv(pubs.REGISTRY_ENV, str(PUBLISHERS))


def _run(capsys, *argv: str) -> tuple[int, str]:
    rc = cli.main(list(argv))
    out = capsys.readouterr()
    return rc, out.out + out.err


def test_shell_reads_the_env_var_or_the_named_file(capsys, monkeypatch):
    rc, out = _run(capsys, "shell")
    assert rc == 0 and "_ENP_RESERVE='75'" in out
    monkeypatch.delenv(pol.POLICY_ENV)
    rc, out = _run(capsys, "shell", str(POLICY))
    assert rc == 0 and "_ENP_CAP='40'" in out


def test_rows_flattens_the_named_cases(capsys):
    rc, out = _run(capsys, "rows", str(CASES))
    assert rc == 0 and out.startswith("decide\t")


def test_check_pin_both_ways(capsys, tmp_path):
    rc, out = _run(capsys, "check-pin", str(POLICY), str(CASES))
    assert rc == 0 and "notify policy pin: OK" in out
    edited = tmp_path / "p.json"
    edited.write_bytes(POLICY.read_bytes().replace(b'"reserve": 75', b'"reserve": 74'))
    rc, out = _run(capsys, "check-pin", str(edited), str(CASES))
    assert rc == 1 and "1 finding(s)" in out


def test_check_copy_both_ways(capsys, tmp_path):
    copy = tmp_path / "copy.json"
    copy.write_bytes(POLICY.read_bytes().replace(b"\n", b"\r\n"))
    assert _run(capsys, "check-copy", str(copy))[0] == 0  # a CRLF checkout is the same policy
    assert _run(capsys, "check-copy", str(copy), str(POLICY))[0] == 0
    copy.write_bytes(POLICY.read_bytes().replace(b'"per_utc_day": 40', b'"per_utc_day": 41'))
    rc, out = _run(capsys, "check-copy", str(copy))
    assert rc == 1 and "!= released policy" in out


def test_am_night_both_ways(capsys, tmp_path):
    am = tmp_path / "alertmanager.yml"
    am.write_text(GOOD, encoding="utf-8")
    rc, out = _run(capsys, "am-night", str(am))
    assert rc == 0 and "quiet-night == 22:00-07:00 Europe/Berlin" in out
    assert _run(capsys, "am-night", str(am), "--policy", str(POLICY))[0] == 0
    am.write_text(GOOD.replace('end_time: "07:00"', 'end_time: "08:00"'), encoding="utf-8")
    rc, out = _run(capsys, "am-night", str(am))
    assert rc == 1 and "07:00-08:00" in out


def test_am_night_without_the_extra_is_blind(capsys, monkeypatch, tmp_path):
    am = tmp_path / "alertmanager.yml"
    am.write_text(GOOD, encoding="utf-8")
    monkeypatch.setitem(sys.modules, "yaml", None)  # `import yaml` now raises ImportError
    rc, out = _run(capsys, "am-night", str(am))
    assert rc == 2 and "BLIND" in out and "ModuleNotFoundError" in out


@pytest.mark.parametrize(
    "argv",
    [
        ("am-night", "{missing}"),
        ("check-copy", "{missing}"),
        ("check-copy", str(POLICY), "{garbage}"),
        ("check-copy", str(POLICY), str(POLICY)),  # FILE compared with itself proves nothing
        ("am-night", "{garbage}"),
        ("shell", "{garbage}"),
        ("rows", "{missing}"),
        ("check-pin", "{missing}", str(CASES)),
    ],
)
def test_unreadable_or_invalid_input_is_blind_exit_2(capsys, tmp_path, argv):
    garbage = tmp_path / "g"
    garbage.write_text("route: [unclosed\n{", encoding="utf-8")
    args = [a.format(missing=tmp_path / "nope", garbage=garbage) for a in argv]
    rc, out = _run(capsys, *args)
    assert rc == 2 and "BLIND" in out


def test_senders_lists_the_registry_and_names_the_uncounted(capsys):
    rc, out = _run(capsys, "senders")
    assert rc == 0 and "7 senders, 0 uncounted: none" in out
    assert "gated     library    shell-library" in out


def test_senders_fires_on_an_undeclared_exemption(capsys, tmp_path):
    reg = tmp_path / "reg.json"
    reg.write_text(PUBLISHERS.read_text(encoding="utf-8").replace('"service", "high-volume-feed"', '"service"'))
    rc, out = _run(capsys, "senders", "--registry", str(reg), "--policy", str(POLICY))
    assert rc == 1 and "'high-volume-feed' from the cap" in out


def test_a_usage_error_is_blind_and_help_is_clean(capsys):
    assert _run(capsys, "no-such-command")[0] == 2  # argparse's own exit, never read as 1 = findings
    assert _run(capsys, "am-night")[0] == 2  # missing required argument
    assert _run(capsys, "rows")[0] == 2  # no packaged cases: the file is required
    assert _run(capsys, "path")[0] == 2  # gone: the package ships no policy to point at
    assert _run(capsys, "--help")[0] == 0


def test_nothing_configured_is_blind_never_a_default(capsys, monkeypatch):
    monkeypatch.delenv(pol.POLICY_ENV)
    monkeypatch.delenv(pubs.REGISTRY_ENV)
    for argv in (("shell",), ("check-copy", str(POLICY)), ("am-night", str(POLICY))):
        rc, out = _run(capsys, *argv)
        assert rc == 2 and pol.POLICY_ENV in out, argv
    rc, out = _run(capsys, "senders")
    assert rc == 2 and pubs.REGISTRY_ENV in out
    rc, out = _run(capsys, "senders", "--registry", str(PUBLISHERS))
    assert rc == 2 and pol.POLICY_ENV in out  # the registry is judged against a policy, which is also required
    rc, out = _run(capsys, "senders", "--registry", str(PUBLISHERS), "--policy", str(POLICY))
    assert rc == 0 and "notify senders: OK" in out


def test_the_module_runs_as_a_script(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    import runpy

    monkeypatch.setattr("sys.argv", ["python -m platform_kit.notify.cli", "shell"])
    # runpy executes a FRESH copy; the one the tests imported is restored by monkeypatch afterwards
    monkeypatch.delitem(sys.modules, "platform_kit.notify.cli", raising=False)
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("platform_kit.notify.cli", run_name="__main__", alter_sys=True)
    assert exited.value.code == 0
    assert "_ENP_RESERVE='75'" in capsys.readouterr().out


def test_check_copy_refuses_the_env_policy_compared_with_itself(capsys, monkeypatch):
    """The env var names the consumer's own copy, so `check-copy <that copy>` would compare a file
    with itself and always pass: a check that cannot fail. It is BLIND (2), never OK."""
    monkeypatch.setenv(pol.POLICY_ENV, str(POLICY))
    rc, out = _run(capsys, "check-copy", str(POLICY))
    assert rc == 2 and "itself" in out
