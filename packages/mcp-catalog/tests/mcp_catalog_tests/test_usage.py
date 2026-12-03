"""The usage meter's verdicts: `judge`, the configs, `assess` both ways, and `main`'s exit codes."""

from __future__ import annotations

import argparse
import json
import pathlib
from collections import Counter
from typing import TYPE_CHECKING, Any

import pytest

from mcp_catalog import cli, clients, usage, usage_report
from mcp_catalog.errors import EXIT_BLIND, EXIT_CLEAN, EXIT_FINDINGS, Blind
from mcp_catalog.usage_scan import Scan, scan
from mcp_catalog_tests._fixture import CONNECTOR
from mcp_catalog_tests.test_usage_scan import NOW, pair, roster_scan, stamp, write

if TYPE_CHECKING:
    from mcp_catalog.catalog import Json


class TestJudge:
    def test_a_failing_shell_tool_is_never_judged(self) -> None:
        assert usage.judge({"Bash": {"ok": 10, "err": 90, "unknown": 0}}) == []

    def test_the_same_rate_on_an_mcp_tool_is_the_finding(self) -> None:
        assert usage.judge({"mcp__x__y": {"ok": 10, "err": 90, "unknown": 0}}) == ["mcp__x__y fails 90/100 calls (90%)"]

    def test_too_few_rated_calls_and_unknown_outcomes_are_not_a_rate(self) -> None:
        assert usage.judge({"mcp__x__y": {"ok": 1, "err": 1, "unknown": 0}}) == []
        assert usage.judge({"mcp__x__y": {"ok": 0, "err": 4, "unknown": 900}}) == []


class TestConfigs:
    def test_an_unreadable_or_missing_config_is_an_error_never_empty(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
        names, err = usage.configured_servers(tmp_path / "bad.json")
        assert names == {}
        assert err
        assert usage.configured_servers(tmp_path / "nope.json")[0] == {}
        assert usage.configured_servers(tmp_path / "nope.json")[1]
        (tmp_path / "list.json").write_text("[]", encoding="utf-8")
        assert usage.configured_servers(tmp_path / "list.json") == ({}, "config is not a JSON object")

    def test_project_servers_and_odd_project_entries(self, tmp_path: pathlib.Path) -> None:
        cfg = {
            "mcpServers": {"metrics": {}},
            "projects": {"/a": {"mcpServers": {"browser": {}, "metrics": {}}}, "/b": 3},
        }
        (tmp_path / "c.json").write_text(json.dumps(cfg), encoding="utf-8")
        assert usage.configured_servers(tmp_path / "c.json") == ({"metrics": "global", "browser": "project:/a"}, None)


@pytest.fixture
def ws(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    (tmp_path / "projects").mkdir()
    cl = tmp_path / "claude.json"
    cl.write_text(
        json.dumps({"mcpServers": {"metrics": {}}, "projects": {"/x": {"mcpServers": {"browser": {}}}}}),
        encoding="utf-8",
    )
    desk = tmp_path / "claude_desktop_config.json"
    desk.write_text(json.dumps({"mcpServers": {"files": {}, "metrics": {}}}), encoding="utf-8")
    return {"projects": tmp_path / "projects", "claude": cl, "desktop": desk, "root": tmp_path}


CATALOG: Json = {
    "servers": {
        "metrics": {"tools": {"query_series": {"tier": "core"}, "list_alerts": {"tier": "core"}}},
        "files": {"tools": {"read_file": {"tier": "scoped"}}},
        "notes": {
            "connector_id": CONNECTOR,
            "tools": {"search-pages": {"tier": "scoped"}, "fetch-page": {"tier": "core"}},
        },
        "local_turn": {"tools": {"finish": {"tier": "scoped"}}},
        "odd": "not a server",
        "bare": {"tools": ["not", "a", "map"]},
        "untiered": {"tools": {"t": {"level": "core"}, "u": None}},
    }
}


class TestAssess:
    def test_the_desktop_only_dead_server_is_flagged_from_both_configs(self, ws: dict[str, pathlib.Path]) -> None:
        sc = roster_scan(ws["projects"])
        roster, _, errs = usage.read_configs(ws["claude"], ws["desktop"])
        assert (roster.get("files"), roster.get("metrics"), errs) == ({"desktop"}, {"global", "desktop"}, [])
        found, rep = usage.assess(sc, roster, errs, None, "absent", days=1, tool_days=30)
        dead = [x for x in found if "user-level" in x]
        assert len(dead) == 1
        assert "files [desktop]" in dead[0]
        assert "called ZERO times" in dead[0]
        assert "metrics" not in dead[0]
        assert any("browser" in x and "project-scoped" in x for x in found)
        cov = {c["server"]: c for c in rep["server_coverage"]}
        assert (cov["metrics"]["called"], cov["metrics"]["served"], cov["metrics"]["calls"]) == (1, 2, 2)
        assert (cov["files"]["called"], cov["files"]["served"], cov["files"]["scopes"]) == (0, 2, ["desktop"])
        assert rep["catalog"] == "absent"
        assert not any("core tool" in x for x in found)

    def test_without_the_desktop_config_the_desktop_only_server_is_invisible(self, ws: dict[str, pathlib.Path]) -> None:
        sc = roster_scan(ws["projects"])
        roster, status, errs = usage.read_configs(ws["claude"], ws["root"] / "nope.json")
        assert (status["desktop"], errs) == ("absent", [])
        found, _ = usage.assess(sc, roster, errs, None, "absent", days=1, tool_days=30)
        assert not any("files" in x for x in found)

    def test_an_unreadable_desktop_config_is_reported_not_empty(self, ws: dict[str, pathlib.Path]) -> None:
        bad = ws["root"] / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        _, status, errs = usage.read_configs(ws["claude"], bad)
        assert status["desktop"].startswith("error")
        assert len(errs) == 1
        assert "UNKNOWN, not zero" in errs[0]

    def test_a_desktop_config_denied_to_read_is_an_error_not_absent(
        self, ws: dict[str, pathlib.Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Path.exists() is False on a denied stat; only a read that finds no file is "absent"
        cfg = ws["root"] / "denied.json"
        real = pathlib.Path.read_text

        def denied(self: pathlib.Path, *a: Any, **k: Any) -> str:
            if self == cfg:
                raise PermissionError("denied")
            return real(self, *a, **k)

        monkeypatch.setattr(pathlib.Path, "exists", lambda self: self != cfg and pathlib.Path.is_file(self))
        monkeypatch.setattr(pathlib.Path, "read_text", denied)
        _, status, errs = usage.read_configs(ws["claude"], cfg)
        assert status["desktop"].startswith("error")
        assert len(errs) == 1

    def test_a_never_called_core_tool_is_named_and_nothing_else(self, ws: dict[str, pathlib.Path]) -> None:
        sc = roster_scan(ws["projects"])
        roster, _, errs = usage.read_configs(ws["claude"], ws["desktop"])
        tiers, aliases = usage.catalog_tiers(CATALOG)
        key = CONNECTOR.lower()
        assert len(tiers) == 6
        assert aliases == {key: ["claude-ai-notes"]}
        assert (tiers[(key, "search-pages")], tiers[("local-turn", "finish")]) == ("scoped", "scoped")
        found, rep = usage.assess(sc, roster, errs, tiers, "ok", days=1, tool_days=30, aliases=aliases)
        core = [x for x in found if "core tool" in x]
        assert len(core) == 1
        assert core[0].startswith("1 core tool(s)")
        assert ": metrics 1 --" in core[0]
        assert rep["core_dead"] == ["metrics/list_alerts"]
        rows = {(r["server"], r["tool"]): r for r in rep["tools"]}
        assert rows[(key, "search-pages")]["last_served"] is None
        assert {c["server"]: c for c in rep["server_coverage"]}["metrics"]["core_dead"] == 1

    @pytest.mark.parametrize(
        ("cat", "why"),
        [
            ({"servers": [{"name": "metrics", "tools": [{"name": "a", "tier": "core"}]}]}, "no `servers` map"),
            ({"servers": {"metrics": {"tools": {"a": {"level": "core"}}}}}, "no tool with a `tier`"),
            ({"servers": {}}, "no tool with a `tier`"),
        ],
    )
    def test_a_catalog_with_no_tiered_tool_is_blind(self, cat: Json, why: str) -> None:
        with pytest.raises(Blind, match=why):
            usage.catalog_tiers(cat)

    def test_an_unreadable_catalog_is_a_finding_not_no_core_tools(self, ws: dict[str, pathlib.Path]) -> None:
        sc = roster_scan(ws["projects"])
        found, _ = usage.assess(sc, {}, [], None, "error: does not parse", days=1, tool_days=30)
        assert any("core-tool check UNKNOWN" in x for x in found)

    def test_many_dead_core_servers_are_capped_and_a_load_failure_with_no_code(self) -> None:
        tiers = {(f"s{i}", "t"): "core" for i in range(10)}
        load: dict[str, Json] = {
            "s0": {"sessions": 5, "lacked": 5, "codes": Counter()},
            "s1": {"sessions": 0, "lacked": 0},
        }
        sc = Scan({}, Counter(), Counter(), 0, 0, {}, load)
        found, _ = usage.assess(sc, {"s0": {"global"}, "s1": {"global"}}, [], tiers, "ok", days=1, tool_days=1)
        assert any(x.startswith("10 core tool(s)") and "+2 more" in x for x in found)
        assert any(x.startswith("s0 did not load in 5/5") and "mostly ?" in x for x in found)

    def test_a_tool_name_with_no_tool_segment_is_its_own_row(self, tmp_path: pathlib.Path) -> None:
        write(
            tmp_path, "m.jsonl", pair("m1", "mcp__x") + pair("m2", "mcp__x__b", at=stamp(2)) + pair("m3", "mcp__x__a")
        )
        sc = scan(tmp_path, 1, 5, now=NOW)
        _, rep = usage.assess(sc, {}, [], None, "absent", days=1, tool_days=5)
        assert {r["tool"] for r in rep["tools"]} == {"mcp__x", "a", "b"}
        assert {c["server"]: c for c in rep["server_coverage"]}["x"]["last_call"] == stamp()[:10]


class TestMain:
    def _main(self, ws: dict[str, pathlib.Path], *extra: str) -> tuple[int, list[str]]:
        lines: list[str] = []
        argv = [
            "usage",
            "--projects",
            str(ws["projects"]),
            "--claude-config",
            str(ws["claude"]),
            "--desktop-config",
            str(ws["desktop"]),
            "--days",
            "1",
            "--tool-days",
            "30",
            *extra,
        ]
        return cli.main(argv, out=lines.append), lines

    def test_no_projects_or_no_calls_is_unknown(
        self, ws: dict[str, pathlib.Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._main({**ws, "projects": ws["root"] / "nope"})[0] == EXIT_BLIND
        assert "usage UNKNOWN, not clean" in capsys.readouterr().err
        assert self._main(ws)[0] == EXIT_BLIND
        assert "no tool calls in 1d" in capsys.readouterr().err

    def test_findings_as_a_table_and_every_tool(self, ws: dict[str, pathlib.Path]) -> None:
        roster_scan(ws["projects"])
        write(ws["projects"], "sh.jsonl", [*pair("sh", "Bash", err=True), pair("u1", "mcp__x__y")[0]])
        rc, lines = self._main(ws, "--per-tool")
        assert rc == EXIT_FINDINGS
        assert lines[0].startswith("window 1d")
        assert any(ln.startswith("Bash") and "exit-nonzero is often deliberate" in ln for ln in lines)
        assert any(ln.startswith("mcp__x__y") and "1 no result" in ln and " - " in ln for ln in lines)
        assert lines[1] == f"{'TOOL':<42} {'CALLS':>8} {'ERRORS':>8} {'RATE':>7}  NOTE"
        assert any(ln.endswith("catalog: absent (core-tool check did not run)") for ln in lines)
        assert any(ln.startswith("\nconfigs: claude.json ok (") for ln in lines)
        assert any(ln.endswith("an uncalled server a standing tax):") for ln in lines)
        assert any(ln.startswith("  SERVER") and ln.endswith("LAST CALL  NOTE") for ln in lines)
        assert any("CONFIGURED, NO CALLS IN 1d" in ln for ln in lines)
        assert "\n  files" in lines
        assert any(ln.startswith("    read_file") and "never" in ln for ln in lines)
        assert any(ln.startswith("FINDING: 1 user-level MCP server(s)") for ln in lines)

    def test_json_with_a_catalog_and_clean(self, ws: dict[str, pathlib.Path]) -> None:
        roster_scan(ws["projects"])
        cat = ws["root"] / "catalog.yaml"
        cat.write_text(
            "servers:\n  metrics:\n    tools:\n      query_series: {tier: core}\n"
            "  files:\n    tools:\n      read_file: {tier: core}\n",
            encoding="utf-8",
        )
        ws["desktop"].write_text(json.dumps({"mcpServers": {"metrics": {}}}), encoding="utf-8")
        ws["claude"].write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        cache = ws["root"] / "usage-cache.json"
        rc, lines = self._main(ws, "--json", "--catalog", str(cat), "--cache", str(cache))
        got = json.loads("\n".join(lines))
        assert (rc, got["catalog"]) == (EXIT_FINDINGS, "ok (2 tool(s), 2 core)")
        assert got["scan"] == {"read": 2, "cached": 0, "cache": "new"} and cache.exists()
        again = json.loads("\n".join(self._main(ws, "--json", "--catalog", str(cat), "--cache", str(cache))[1]))
        assert again["scan"] == {"read": 0, "cached": 2, "cache": None}
        assert got["findings"] == ["1 core tool(s) called 0 times in 30d: files 1 -- demote them in the catalog"]
        assert list(got) == [
            "checked_at", "window_days", "sessions", "files", "scan", "calls", "findings", "top", "repeats",
            "hook_blocks", "shapes", "configs", "servers", "dead_servers", "tool_window_days", "catalog",
            "core_dead", "server_coverage", "tools",
        ]  # fmt: skip
        assert got["calls"] == sum(t["calls"] for t in got["top"])
        cat.write_text("servers:\n  metrics:\n    tools:\n      query_series: {tier: core}\n", encoding="utf-8")
        assert self._main(ws, "--catalog", str(cat))[0] == EXIT_CLEAN

    def test_the_desktop_default_honours_appdata(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.setenv("APPDATA", str(tmp_path / "roam"))
        p = argparse.ArgumentParser()
        usage.add_arguments(p)
        assert p.parse_args([]).desktop_config == clients.user_desktop_config(tmp_path)
        win = clients.desktop_config(tmp_path, "win32", str(tmp_path / "roam"))
        assert win == clients.user_desktop_config(tmp_path, "win32")

    def test_a_catalog_that_does_not_load_is_a_finding(self, ws: dict[str, pathlib.Path]) -> None:
        roster_scan(ws["projects"])
        rc, lines = self._main(ws, "--json", "--catalog", str(ws["root"] / "none.yaml"))
        got = json.loads("\n".join(lines))
        assert rc == EXIT_FINDINGS
        assert got["catalog"].startswith("error: ")
        assert any("core-tool check UNKNOWN" in x for x in got["findings"])


class TestReport:
    def test_repeated_shapes_skip_primitives_and_hook_blocks_are_counted(self) -> None:
        shapes = Counter({"git status": 30, "grep x": 99, "make y": 24, "": 50})
        sc = Scan({}, shapes, Counter({"guard: no x": 2}), 1, 1, {}, {})
        assert usage_report.repeats(sc) == [("git status", 30)]
        report: Json = {
            "catalog": "ok (1 tool(s), 1 core)",
            "tool_window_days": 1,
            "server_coverage": [],
            "dead_servers": [],
            "tools": [],
        }
        lines: list[str] = []
        usage_report.print_report(sc, report, [], {}, days=1, per_tool=False, out=lines.append)
        assert "\nRepeated shell shapes -- a command run this often is a tool that does not exist:" in lines
        assert f"  {'git status':<40} {30:>5}" in lines
        assert f"  {'guard: no x':<56} {2:>4}" in lines
        assert "\nconfigs:    catalog: ok (1 tool(s), 1 core)" in lines

    def test_a_coverage_row_names_load_and_core_gaps(self) -> None:
        row = {"server": "x", "scopes": [], "called": 0, "served": 2, "calls": 0, "last_call": None}
        report: Json = {
            "catalog": "absent",
            "tool_window_days": 1,
            "server_coverage": [{**row, "load_lacked": 2, "load_sessions": 9, "core_dead": 1}],
            "dead_servers": [],
            "tools": [],
        }
        lines: list[str] = []
        usage_report.print_report(
            Scan({}, Counter(), Counter(), 0, 0, {}, {}), report, [], {}, days=1, per_tool=False, out=lines.append
        )
        assert lines[-1].endswith("did not load in 2/9 session(s); 1 core tool(s) never called")
        assert lines[-1].startswith(f"  {'x':<30} {'-':<16} {'0/2':>13} {0:>8} {'-':>11}  ")
