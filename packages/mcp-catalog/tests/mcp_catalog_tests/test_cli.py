"""The `mcp-catalog` command: every subcommand's exit 0 / 1 / 2 through `guarded(main)`."""

from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from mcp_catalog import cli
from mcp_catalog import run as run_mod
from mcp_catalog.clients import read_json
from mcp_catalog.errors import EXIT_BLIND, EXIT_CLEAN, EXIT_FINDINGS, Blind, Finding, Refused
from mcp_catalog.layout import DEFAULT_AGENT_MARK, LAYOUT_FILE
from mcp_catalog_tests._fixture import Repo, base_catalog
from mcp_catalog_tests.test_agents import agent_catalog
from mcp_catalog_tests.test_live_clients import Workstation
from mcp_catalog_tests.test_render_gateway import OLD, desktop_catalog, gateway_server

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mcp_catalog.catalog import Json

NOPE = "mcp__ops__ops_run_cmd, mcp__ops__nope"


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> Repo:
    r = Repo(tmp_path / "tools")
    r.write()
    return r


class Run:
    """`guarded(main(argv))` against one fixture repository: (exit code, printed lines)."""

    def __init__(self, repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
        self.repo = repo
        self.capsys = capsys

    def __call__(self, *argv: str, stdin: str = "", **kw: object) -> tuple[int, list[str]]:
        lines: list[str] = []

        def go() -> int:
            return cli.main(list(argv), root=self.repo.root, out=lines.append, stdin=lambda: stdin, **kw)  # type: ignore[arg-type]

        rc = cli.guarded(go)
        captured = self.capsys.readouterr()
        return rc, lines + (captured.out + captured.err).splitlines()


@pytest.fixture
def run(repo: Repo, capsys: pytest.CaptureFixture[str]) -> Run:
    return Run(repo, capsys)


class TestCheck:
    def test_clean_findings_and_blind(self, repo: Repo, run: Run) -> None:
        assert run("check")[0] == EXIT_CLEAN
        repo.write(alpha=NOPE)
        rc, lines = run("check")
        assert rc == EXIT_FINDINGS
        assert lines[0].startswith("CHARTER agents/alpha.md names mcp__ops__nope")
        (repo.root / "catalog" / "catalog.yaml").write_text("servers: [unclosed", encoding="utf-8")
        rc, lines = run("check")
        assert rc == EXIT_BLIND
        assert any(ln.startswith("mcp-catalog: DID NOT FINISH LOOKING") for ln in lines)

    def test_write_and_prune_baseline_flags_reach_the_baseline(self, repo: Repo, run: Run) -> None:
        repo.write(alpha=NOPE)
        assert run("check", "--write-baseline") == (EXIT_CLEAN, ["wrote catalog/baseline.txt: 1 key(s)"])
        repo.write(baseline=["charter-unknown alpha mcp__ops__nope"])  # the finding is fixed: the line is stale
        assert run("check")[0] == EXIT_FINDINGS
        assert run("check", "--prune-baseline")[0] == EXIT_CLEAN

    @pytest.mark.parametrize("flags", [("--write-baseline",), ("--against", "HEAD")])
    def test_baseline_flags_with_no_baseline_in_the_layout_refuse(
        self, repo: Repo, run: Run, flags: tuple[str, ...]
    ) -> None:
        toml = repo.root / LAYOUT_FILE
        toml.write_text(
            toml.read_text(encoding="utf-8").replace('baseline = "catalog/baseline.txt"\n', ""), encoding="utf-8"
        )
        assert run("check")[0] == EXIT_CLEAN
        rc, lines = run("check", *flags)
        assert rc == EXIT_FINDINGS
        assert lines == [
            f"mcp-catalog: REFUSED (nothing written) -- {flags[0]} needs a `baseline` file in {LAYOUT_FILE}"
        ]

    def test_against_a_ref_with_no_git_is_blind(self, run: Run) -> None:
        rc, lines = run("check", "--against", "HEAD")
        assert rc == EXIT_BLIND
        assert "DID NOT FINISH LOOKING" in lines[-1]

    def test_extra_checks_run_with_the_rest(self, run: Run) -> None:
        rc, lines = run("check", extra=[lambda _idx, _layout: [Finding("dup-launcher z", "EXTRA z")]])
        assert rc == EXIT_FINDINGS
        assert lines[0] == "EXTRA z"


class TestCheckLive:
    @pytest.fixture
    def ws(self, repo: Repo, monkeypatch: pytest.MonkeyPatch) -> Workstation:
        monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda _cls: repo.home))
        monkeypatch.setenv("APPDATA", str(repo.root / "appdata"))
        monkeypatch.setattr(sys, "platform", "win32")
        ws = Workstation(repo)
        ws.live(desktop={})
        return ws

    def _install(self, repo: Repo) -> None:
        dst = repo.home / ".claude" / "agents"
        dst.mkdir(parents=True, exist_ok=True)
        for nm in ("alpha", "beta"):
            text = (repo.root / "agents" / f"{nm}.md").read_text(encoding="utf-8")
            (dst / f"{nm}.md").write_text(text, encoding="utf-8")

    def test_live_reads_the_home_configs_and_installed_charters(self, repo: Repo, run: Run, ws: Workstation) -> None:
        rc, lines = run("check", "--live", "--no-probe")
        assert rc == EXIT_FINDINGS
        assert any("alpha.md is not installed" in ln for ln in lines)
        self._install(repo)
        rc, lines = run("check", "--live")
        assert rc == EXIT_CLEAN
        assert lines[-1].endswith("| repo + live clients/matchers")
        assert lines[-2] == run_mod.PROBE_NOT_RUN  # said once, just before the summary
        assert lines.count(run_mod.PROBE_NOT_RUN) == 1
        assert ws.desktop.exists()

    def test_the_probe_reaches_inline_servers_unless_no_probe(self, repo: Repo, run: Run, ws: Workstation) -> None:
        repo.write(cat=agent_catalog())
        calls: list[Sequence[str]] = []

        def probe(argv: Sequence[str], _cwd: pathlib.Path) -> set[str]:
            calls.append(argv)
            return {"forecast"}

        ws.live({"ops": ws.good["ops"]}, {})
        run("check", "--live", "--no-probe", probe=probe)
        assert calls == []
        run("check", "--live", probe=probe)
        assert calls == [["srv", "--tools=forecast", "--ro=false"]]

    def test_an_absent_desktop_config_is_no_blindness_but_an_unreadable_one_is(
        self, repo: Repo, run: Run, ws: Workstation
    ) -> None:
        self._install(repo)
        ws.desktop.unlink()
        assert run("check", "--live")[0] == EXIT_CLEAN  # no catalog server launches on the desktop
        ws.desktop.mkdir()
        rc, lines = run("check", "--live")
        assert rc == EXIT_BLIND
        assert "cannot read claude_desktop config" in lines[-1]


class TestRender:
    def test_render_one_server_and_every_server(self, repo: Repo, run: Run) -> None:
        rc, lines = run("render", "--client", "claude_code", "--server", "ops", "--have", "KEY_A")
        assert rc == EXIT_CLEAN
        got = json.loads("\n".join(lines))
        assert got["env"] == ["KEY_A"]
        assert got["args"] == [f"{repo.root.as_posix()}/gw.dll"]
        rc, lines = run("render", "--client", "claude_code", "--set", "repo_root=/elsewhere")
        assert rc == EXIT_CLEAN
        assert json.loads("\n".join(lines))["ops"]["args"] == ["/elsewhere/gw.dll"]

    def test_a_refused_render_exits_1_on_stderr(self, run: Run) -> None:
        rc, lines = run("render", "--client", "claude_code", "--server", "ops", "--have", "KEY_B")
        assert rc == EXIT_FINDINGS
        assert lines[0].startswith("ops (claude_code)")  # bare: no prefix on what a caller reads
        assert "KEY_A" in lines[0]

    def test_a_catalog_that_fails_its_schema_refuses_every_writer(self, repo: Repo, run: Run) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["scope"] = "nowhere"
        repo.write(cat=cat)
        rc, lines = run("render", "--client", "claude_code")
        assert rc == EXIT_FINDINGS
        assert "catalog/catalog.yaml fails its schema" in lines[0]


class TestRenderCharter:
    @pytest.fixture
    def charter(self, repo: Repo) -> pathlib.Path:
        repo.write(cat=agent_catalog())
        return repo.root / "agents" / "beta.md"

    def test_out_then_check_current_then_drift_then_missing(self, repo: Repo, run: Run, charter: pathlib.Path) -> None:
        dst = repo.home / "agents" / "beta.md"
        rc, lines = run("render-charter", "--charter-file", str(charter), "--out", str(dst))
        assert (rc, lines) == (EXIT_CLEAN, [f"rendered beta.md -> {dst} (inline servers: weather)"])
        assert DEFAULT_AGENT_MARK in dst.read_text(encoding="utf-8")
        assert run("render-charter", "--charter-file", str(charter), "--check", str(dst)) == (
            EXIT_CLEAN,
            ["CHECK: beta.md current (inline servers: weather)"],
        )
        dst.write_text("x", encoding="utf-8")
        rc, lines = run("render-charter", "--charter-file", str(charter), "--check", str(dst))
        want = "CHECK: beta.md DIFFERS from the catalog render of its source (inline servers: weather)"
        assert (rc, lines[0]) == (EXIT_FINDINGS, want)
        dst.unlink()
        rc, lines = run("render-charter", "--charter-file", str(charter), "--check", str(dst))
        assert (rc, lines[0]) == (EXIT_FINDINGS, "CHECK: beta.md NOT installed (inline servers: weather)")

    def test_a_charter_with_no_inline_server(self, repo: Repo, run: Run, charter: pathlib.Path) -> None:
        dst = repo.home / "a.md"
        src = repo.root / "agents" / "alpha.md"
        _, lines = run("render-charter", "--charter-file", str(src), "--out", str(dst))
        assert lines == [f"rendered alpha.md -> {dst} (inline servers: none)"]
        assert dst.read_text(encoding="utf-8") == src.read_text(encoding="utf-8")
        assert charter.exists()

    def test_an_unreadable_charter_is_blind(self, repo: Repo, run: Run) -> None:
        rc, lines = run("render-charter", "--charter-file", str(repo.root / "nope.md"), "--out", str(repo.home / "x"))
        assert rc == EXIT_BLIND
        assert "cannot read charter" in lines[-1]

    def test_a_schema_failure_refuses_out_but_is_blind_for_check(
        self, repo: Repo, run: Run, charter: pathlib.Path
    ) -> None:
        cat = agent_catalog()
        cat["servers"]["ops"]["scope"] = "nowhere"
        repo.write(cat=cat)
        out = str(repo.home / "x")
        assert run("render-charter", "--charter-file", str(charter), "--out", out)[0] == EXIT_FINDINGS
        assert run("render-charter", "--charter-file", str(charter), "--check", out)[0] == EXIT_BLIND


class TestRenderDesktop:
    @pytest.fixture
    def cfg(self, repo: Repo) -> pathlib.Path:
        repo.write(cat=desktop_catalog())
        path = repo.home / "desk.json"
        path.write_text(json.dumps(OLD), encoding="utf-8")
        return path

    def test_writes_bomless_json_and_prints_names_never_values(self, run: Run, cfg: pathlib.Path) -> None:
        stdin = "\ufeff" + json.dumps({"ops": {"KEY_A": "a1"}})
        rc, lines = run("render-desktop", "--config", str(cfg), stdin=stdin)
        on_disk = cfg.read_bytes()
        assert rc == EXIT_CLEAN
        assert not on_disk.startswith(b"\xef\xbb\xbf")
        assert json.loads(on_disk)["mcpServers"]["ops"]["env"] == {"KEY_A": "a1"}
        assert lines == ["desktop: 2 server(s): ops[1 env], search[1 env] | removed: localfs"]

    def test_no_stdin_carries_every_value_and_nothing_removed_prints_no_tail(self, run: Run, cfg: pathlib.Path) -> None:
        run("render-desktop", "--config", str(cfg), stdin="")
        rc, lines = run("render-desktop", "--config", str(cfg), stdin="  ")
        assert rc == EXIT_CLEAN
        assert lines == ["desktop: 2 server(s): ops[1 env], search[1 env]"]

    @pytest.mark.parametrize(
        ("stdin", "why"), [("{not json", "stdin is not JSON"), ('{"ops": 1}', "must be a JSON object")]
    )
    def test_bad_stdin_refuses_and_leaves_the_file_untouched(
        self, run: Run, cfg: pathlib.Path, stdin: str, why: str
    ) -> None:
        before = cfg.read_bytes()
        rc, lines = run("render-desktop", "--config", str(cfg), stdin=stdin)
        assert rc == EXIT_FINDINGS
        assert why in lines[0]
        assert cfg.read_bytes() == before

    def test_a_write_that_does_not_parse_back_is_blind(
        self, run: Run, cfg: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = read_json

        def flaky(path: pathlib.Path, what: str) -> Json:
            return {} if "re-read" in what else real(path, what)

        monkeypatch.setattr(cli, "read_json", flaky)
        rc, lines = run("render-desktop", "--config", str(cfg), stdin="")
        assert rc == EXIT_BLIND
        assert "does not parse back as rendered" in lines[-1]


class TestRenderGateway:
    def test_rules_for_a_gateway_server_and_refusals(self, repo: Repo, run: Run) -> None:
        cat = base_catalog()
        cat["servers"]["gw"] = gateway_server()
        repo.write(cat=cat)
        rc, lines = run("render-gateway", "--server", "gw")
        assert rc == EXIT_CLEAN
        assert json.loads("\n".join(lines))["mcpAuthorization"]["rules"][1] == (
            'mcp.tool.target == "r" && mcp.tool.name in ["s"]'
        )
        assert run("render-gateway", "--server", "ops")[0] == EXIT_FINDINGS
        rc, lines = run("render-gateway", "--server", "nope")
        assert (rc, lines[0]) == (EXIT_FINDINGS, "mcp-catalog: REFUSED (nothing written) -- no catalog server 'nope'")


class TestStrays:
    def test_strays_prints_one_name_per_line(self, repo: Repo, run: Run) -> None:
        repo.write(cat=desktop_catalog())
        cfg = repo.home / "code.json"
        cfg.write_text(json.dumps({"mcpServers": {"files": {}, "ops": {}}}), encoding="utf-8")
        assert run("strays", "--config", str(cfg)) == (EXIT_CLEAN, ["files"])
        assert run("strays", "--config", str(repo.home / "absent.json"))[0] == EXIT_BLIND


class TestEntry:
    def test_a_crash_exits_2_never_0_or_1(self, capsys: pytest.CaptureFixture[str]) -> None:
        def boom() -> int:
            raise KeyError("x")

        assert cli.guarded(boom, "tool") == EXIT_BLIND
        assert "tool: CRASHED -- KeyError" in capsys.readouterr().out

    def test_a_missing_layout_file_is_blind(self, tmp_path: pathlib.Path) -> None:
        with pytest.raises(Blind, match=f"cannot read .*{LAYOUT_FILE}"):
            cli.main(["check"], root=tmp_path)

    def test_root_flag_and_argv_from_sys(self, repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "argv", ["mcp-catalog", "--root", str(repo.root), "check"])
        lines: list[str] = []
        assert cli.main(out=lines.append) == EXIT_CLEAN
        assert lines[-1].startswith("catalog: 3 servers")

    def test_stdin_defaults_to_the_process_stdin(self, repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
        repo.write(cat=desktop_catalog())
        cfg = repo.home / "desk.json"
        cfg.write_text(json.dumps(OLD), encoding="utf-8")
        fake = io.TextIOWrapper(io.BytesIO(json.dumps({"ops": {"KEY_A": "z"}}).encode()), encoding="utf-8")
        monkeypatch.setattr(sys, "stdin", fake)
        assert cli.main(["render-desktop", "--config", str(cfg)], root=repo.root, out=lambda _s: None) == EXIT_CLEAN
        assert json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["ops"]["env"] == {"KEY_A": "z"}


class TestStreams:
    @pytest.mark.parametrize(
        ("exc", "rc", "attr"),
        [(Blind("a \u2192 b"), EXIT_BLIND, "stdout"), (Refused("a \u2192 b"), EXIT_FINDINGS, "stderr")],
    )
    def test_an_unencodable_message_keeps_its_exit_code(
        self, monkeypatch: pytest.MonkeyPatch, exc: Exception, rc: int, attr: str
    ) -> None:
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252")
        monkeypatch.setattr(sys, attr, stream)
        monkeypatch.setattr(sys, "stderr" if attr == "stdout" else "stdout", io.StringIO())  # no reconfigure

        def fail() -> int:
            raise exc

        assert cli.guarded(fail, "tool") == rc
        stream.flush()
        assert b"a \\u2192 b" in raw.getvalue()


class TestAtomicWrite:
    def test_a_failed_swap_leaves_no_temp_file(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(_src: object, _dst: object) -> None:
            raise OSError("nope")

        monkeypatch.setattr(os, "replace", broken)
        with pytest.raises(OSError, match="nope"):
            cli.atomic_write(tmp_path / "d" / "f.txt", "x")
        assert list((tmp_path / "d").iterdir()) == []

    def test_a_file_that_does_not_read_back_is_blind(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(pathlib.Path, "read_text", lambda _self, **_k: "other")
        with pytest.raises(Blind, match="POST-CHECK FAILED"):
            cli.atomic_write(tmp_path / "f.txt", "x")


def test_the_console_entry_runs_in_a_fresh_process(repo: Repo) -> None:
    code = "from mcp_catalog import cli; raise SystemExit(cli.guarded(cli.main))"
    got = subprocess.run(
        [sys.executable, "-c", code, "--root", str(repo.root), "check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert got.returncode == EXIT_CLEAN, got.stdout + got.stderr
