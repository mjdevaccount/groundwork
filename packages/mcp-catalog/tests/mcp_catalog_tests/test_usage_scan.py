"""One pass over transcripts: command shapes, both windows, dedup across files, load failures."""

from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from typing import TYPE_CHECKING, Any

import pytest

from mcp_catalog import usage, usage_scan
from mcp_catalog.usage_scan import Scan, canonical_tool, command_shape, extract, scan, server_of

if TYPE_CHECKING:
    import pathlib


NOW = time.time()


@pytest.fixture(autouse=True)
def _through_the_cache(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Every scan in this module also runs cold and then warm through a cache, and must equal the plain scan."""
    plain = usage_scan.scan

    def checked(projects: pathlib.Path, *a: Any, **kw: Any) -> Scan:
        want = plain(projects, *a, **kw)
        cache = tmp_path_factory.mktemp("cache") / "usage.json"
        cold = plain(projects, *a, cache_path=cache, **kw)
        warm = plain(projects, *a, cache_path=cache, **kw)
        assert cold[:7] == want[:7] == warm[:7]
        assert (want.cache, cold.cache, cold.cached, warm.cache, warm.read, warm.cached) == (
            "none",
            "new",
            0,
            None,
            0,
            cold.read,
        )
        return want

    monkeypatch.setattr(sys.modules[__name__], "scan", checked)


def stamp(age_days: float = 0.0) -> str:
    """A record timestamp an hour before NOW, `age_days` further back."""
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - 3600 - age_days * 86400))


def pair(uid: str, name: str = "mcp__x__y", err: object = False, at: str | None = None, **use: Any) -> list[str]:
    """A tool_use record and its tool_result."""
    t = at or stamp()
    block = {"type": "tool_use", "id": uid, "name": name, "input": use.get("input", {})}
    res = {"type": "tool_result", "tool_use_id": uid, "is_error": err, "content": use.get("content", "x")}
    return [
        json.dumps({"timestamp": t, "type": "assistant", "message": {"content": [block]}}),
        json.dumps({"timestamp": t, "type": "user", "message": {"content": [res]}}),
    ]


def delta(
    uid: str | None, sid: str, added: list[str], failed: list[object] | None = None, at: str | None = None
) -> list[str]:
    """A `deferred_tools_delta` attachment: the tools a session was served and the servers that failed."""
    fails = [{"name": n, "errorCode": "CONNECT_TIMEOUT"} if isinstance(n, str) else n for n in failed or []]
    att = {"type": "deferred_tools_delta", "addedNames": added, "failedMcpServers": fails}
    rec: dict[str, Any] = {"timestamp": at or stamp(), "type": "attachment", "sessionId": sid, "attachment": att}
    if uid is not None:
        rec["uuid"] = uid
    return [json.dumps(rec)]


def write(d: pathlib.Path, name: str, lines: list[str], age_min: float | None = None) -> pathlib.Path:
    p = d / name
    p.write_text("\n".join(lines), encoding="utf-8")
    if age_min is not None:
        os.utime(p, (NOW - 60 * age_min, NOW - 60 * age_min))
    return p


ROSTER_SERVED = [
    "mcp__metrics__query_series",
    "mcp__metrics__list_alerts",
    "mcp__files__read_file",
    "mcp__files__write_file",
    "ScheduleCreate",
]
NOTES_ALIAS_TOOL = "mcp__claude_ai_Notes__fetch-page"


def roster_scan(projects: pathlib.Path) -> Scan:
    """Two windows over one corpus: a 1-day failure window and a 30-day tool window."""
    write(
        projects,
        "s1.jsonl",
        delta("d1", "S1", [*ROSTER_SERVED, NOTES_ALIAS_TOOL])
        + pair("n1", NOTES_ALIAS_TOOL)
        + pair("g1", "mcp__metrics__query_series")
        + pair("g2", "mcp__metrics__query_series", err=True, at=stamp(10)),
    )
    write(projects, "old.jsonl", pair("o1", "Read", at=stamp(10)), age_min=10 * 1440)
    return scan(projects, 1, 30, now=NOW)


class TestShapes:
    @pytest.mark.parametrize(
        ("cmd", "want"),
        [
            ("cd /w/project && git status --short", "git status"),
            ("DB_URL=x python3 scripts/lint_docs.py", "python3 lint_docs.py"),
            ("grep -rn 'foo' .", "grep"),
            ("docker exec -i web-1 sh", "docker exec"),
            ("", ""),
            ("cd /w/project\necho hi; git log --oneline", "echo"),
            ("cd '/w/path with space' && git status", "git status"),
            ("python - <<'EOF'\nprint(1)\nEOF", "python"),
            ("time git push", "git push"),
            ("do done", ""),
            ("git --version", "git"),
        ],
    )
    def test_command_shape(self, cmd: str, want: str) -> None:
        assert command_shape(cmd) == want

    def test_server_and_tool_names(self) -> None:
        assert server_of("mcp__metrics__query_series") == "metrics"
        assert server_of("mcp__local-ops__run_cmd") == "local-ops"
        assert server_of("mcp__Local_Ops__run_cmd") == "local-ops"
        assert server_of("Bash") is None
        assert canonical_tool("mcp__Local_Ops__run_cmd") == "mcp__local-ops__run_cmd"
        assert canonical_tool("mcp__x") == "mcp__x"
        assert canonical_tool("Bash") == "Bash"


class TestScan:
    def test_a_shared_call_is_counted_once_and_the_newest_file_owns_it(self, tmp_path: pathlib.Path) -> None:
        write(tmp_path, "a.jsonl", pair("t1") + pair("t2", err=True), age_min=30)
        write(tmp_path, "b.jsonl", pair("t1") + pair("t2", err=True) + pair("t3"), age_min=10)
        sc = scan(tmp_path, 1, now=NOW)
        assert (sc.stats["mcp__x__y"], sc.files, sc.sessions) == ({"ok": 2, "err": 1, "unknown": 0}, 2, 1)
        write(tmp_path, "a.jsonl", pair("t1") + pair("t2", err=True), age_min=10)
        write(tmp_path, "b.jsonl", pair("t1") + pair("t2", err=True) + pair("t3"), age_min=30)
        sc = scan(tmp_path, 1, now=NOW)
        assert (sc.stats["mcp__x__y"], sc.files, sc.sessions) == ({"ok": 2, "err": 1, "unknown": 0}, 2, 2)
        write(tmp_path, "b.jsonl", pair("t9"))
        assert scan(tmp_path, 1, now=NOW).stats["mcp__x__y"] == {"ok": 2, "err": 1, "unknown": 0}

    def test_two_windows_served_rows_and_the_file_count(self, tmp_path: pathlib.Path) -> None:
        sc = roster_scan(tmp_path)
        assert sc.files == 1  # the 10-day-old file is read for the tool window, not counted
        assert (sc.tools["mcp__files__read_file"]["last_served"] or "")[:10] == stamp()[:10]
        assert sc.stats["mcp__metrics__query_series"] == {"ok": 1, "err": 0, "unknown": 0}
        series = sc.tools["mcp__metrics__query_series"]
        assert (series["calls"], series["err"]) == (2, 1)
        assert sc.tools["mcp__files__read_file"]["calls"] == 0
        assert "ScheduleCreate" not in sc.tools

    def test_a_server_that_did_not_load_is_lacked_once_per_session(self, tmp_path: pathlib.Path) -> None:
        lines: list[str] = []
        for i in range(6):
            lines += delta(f"f{i}", f"L{i}", ["mcp__metrics__query_series"], failed=["search"])
        for i in range(20):
            lines += delta(f"ok{i}", f"K{i}", ["mcp__search__search_web"])
        lines += delta("r1", "R", [], failed=["search"])
        lines += delta("r2", "R", ["mcp__search__search_web"])
        lines += pair("c1", "mcp__metrics__query_series")
        write(tmp_path, "x.jsonl", lines)
        write(tmp_path, "y.jsonl", delta("f0", "COPY", [], failed=["search"]))  # a copy: same uuid
        sc = scan(tmp_path, 1, 1, now=NOW)
        assert (sc.load["search"]["sessions"], sc.load["search"]["lacked"]) == (27, 6)
        roster = {"search": {"global"}, "metrics": {"global"}}
        found, _ = usage.assess(sc, roster, [], None, "absent", days=1, tool_days=1)
        assert any(x.startswith("search did not load in 6/27") and "CONNECT_TIMEOUT" in x for x in found)
        found, _ = usage.assess(sc, {"metrics": {"global"}}, [], None, "absent", days=1, tool_days=1)
        assert not any("did not load" in x for x in found)

    def test_odd_records_are_skipped_never_a_crash(self, tmp_path: pathlib.Path) -> None:
        lines = [
            '{"type": "tool_use", "trunc',  # a torn tail
            '["tool_use"]',  # not a record
            json.dumps({"type": "tool_use"}),  # no timestamp
            json.dumps({"timestamp": stamp(), "message": {"content": "tool_use as text"}}),
            json.dumps({"timestamp": stamp(), "message": {"content": [3, {"type": "tool_use", "name": "Read"}]}}),
            json.dumps({"timestamp": stamp(), "message": {"content": [{"type": "tool_result", "tool_use_id": "zz"}]}}),
            json.dumps({"timestamp": stamp(40), "message": {"content": [{"type": "tool_use", "id": "old"}]}}),
            "plain line",
        ]
        lines += delta(None, "S", ["mcp__a__b"], failed=["bare", {"name": "", "errorCode": "X"}, {"name": "nocode"}])
        lines += delta(None, "S", ["mcp__a__b"])
        write(tmp_path, "z.jsonl", lines)
        (tmp_path / "dir.jsonl").mkdir()  # cannot be opened: read as empty
        write(tmp_path, "ancient.jsonl", pair("a1", "Read"), age_min=90 * 1440)  # older than both windows
        sc = scan(tmp_path, 1)
        assert sc.stats == {"Read": {"ok": 0, "err": 0, "unknown": 1}}
        assert dict(sc.load["bare"]["codes"]) == {"CONNECT_TIMEOUT": 1}
        assert dict(sc.load["nocode"]["codes"]) == {"?": 1}
        assert sc.load["a"] == {"sessions": 1, "lacked": 0, "codes": Counter()}

    def test_results_shapes_blocks_and_error_spellings(self, tmp_path: pathlib.Path) -> None:
        blocked = [{"type": "text", "text": "PreToolUse hook: BLOCKED: no raw sql\nmore"}, "junk"]
        lines = (
            pair("b1", "Bash", err=True, input={"command": "git status"}, content=blocked)
            + pair("b2", "Bash", err="True", input={"command": ""}, content="PreToolUse said no")
            + pair("b3", "mcp__x__y", err="False")
            + pair("b4", "mcp__x__y", err=True, at=stamp(5))  # tool window only
            + pair("b5", "Bash", at=stamp(5))  # neither window keeps a shell call this old
        )
        write(tmp_path, "s.jsonl", lines)
        sc = scan(tmp_path, 1, 10, now=NOW)
        assert sc.stats["Bash"] == {"ok": 0, "err": 2, "unknown": 0}
        assert sc.stats["mcp__x__y"] == {"ok": 1, "err": 0, "unknown": 0}
        assert sc.shapes == Counter({"git status": 1})
        assert sc.blocked == Counter({"no raw sql": 1, "unlabelled": 1})
        assert (sc.tools["mcp__x__y"]["calls"], sc.tools["mcp__x__y"]["err"]) == (2, 1)

    def test_a_delta_counts_only_in_the_windows_it_falls_in(self, tmp_path: pathlib.Path) -> None:
        write(tmp_path, "d.jsonl", delta("d1", "S", ["mcp__a__b"], failed=["c"], at=stamp(5)))
        wide_tool = scan(tmp_path, 1, 10, now=NOW)  # in the tool window only: served, no load
        assert (wide_tool.tools["mcp__a__b"]["last_served"] or "")[:10] == stamp(5)[:10]
        assert wide_tool.load == {}
        wide_fail = scan(tmp_path, 10, 1, now=NOW)  # in the failure window only: load, no served date
        assert "mcp__a__b" not in wide_fail.tools
        assert wide_fail.load["c"]["lacked"] == 1

    def test_a_call_with_no_id_and_no_name(self, tmp_path: pathlib.Path) -> None:
        rec = {"timestamp": stamp(), "message": {"content": [{"type": "tool_use"}, {"type": "tool_use"}]}}
        write(tmp_path, "n.jsonl", [json.dumps(rec)])
        assert scan(tmp_path, 1).stats == {"?": {"ok": 0, "err": 0, "unknown": 2}}


class TestCache:
    def test_other_subcommands_reset_the_cache(self, tmp_path: pathlib.Path) -> None:
        write(tmp_path, "s.jsonl", pair("b1", "Bash", input={"command": "kubectl get pods"}))
        cache = tmp_path / "c.json"
        assert usage_scan.scan(tmp_path, 1, now=NOW, cache_path=cache).shapes == Counter({"kubectl get": 1})
        narrow = usage_scan.scan(tmp_path, 1, now=NOW, subcommands=frozenset({"git"}), cache_path=cache)
        assert (narrow.cache, narrow.read, narrow.shapes) == ("reset (another version)", 1, Counter({"kubectl": 1}))

    def test_an_unreadable_file_is_not_cached(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "dir.jsonl").mkdir()
        write(tmp_path, "s.jsonl", pair("t1"))
        cache = tmp_path / "c.json"
        cold = usage_scan.scan(tmp_path, 1, now=NOW, cache_path=cache)
        warm = usage_scan.scan(tmp_path, 1, now=NOW, cache_path=cache)
        assert (cold.files, cold.read, warm.read, warm.cached) == (2, 1, 0, 1)
        assert list(json.loads(cache.read_text(encoding="utf-8"))["files"]) == [str(tmp_path / "s.jsonl")]

    def test_a_cache_built_under_one_window_replays_under_another(self, tmp_path: pathlib.Path) -> None:
        write(tmp_path, "a.jsonl", pair("t1", at=stamp(3)) + pair("t2", "Bash", input={"command": "git log"}))
        write(tmp_path, "b.jsonl", delta("d1", "S", ["mcp__a__b"], failed=["c"], at=stamp(8)) + pair("t1", at=stamp(3)))
        cache = tmp_path / "c.json"
        usage_scan.scan(tmp_path, 1, 2, now=NOW, cache_path=cache)
        for days, tool_days in ((1, 1), (5, 5), (10, 2), (2, 10)):
            warm = usage_scan.scan(tmp_path, days, tool_days, now=NOW, cache_path=cache)
            assert warm.read == 0 and warm[:7] == usage_scan.scan(tmp_path, days, tool_days, now=NOW)[:7]

    def test_malformed_records_outside_any_window_never_crash(self, tmp_path: pathlib.Path) -> None:
        old = stamp(400)
        blocks: list[object] = [
            {"type": "tool_result", "tool_use_id": "q", "is_error": True, "content": [{"text": None}, {"text": 5}]},
            {"type": "tool_use", "id": "n", "name": 7},
        ]
        lines = [
            json.dumps({"timestamp": old, "message": {"content": blocks}}),
            json.dumps({"timestamp": old, "message": "x"}),
        ]
        write(tmp_path, "m.jsonl", lines + pair("t1"))
        assert usage_scan.scan(tmp_path, 1, now=NOW).stats == {"mcp__x__y": {"ok": 1, "err": 0, "unknown": 0}}

    def test_a_failed_cache_save_keeps_the_scan(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "p").mkdir()
        write(tmp_path / "p", "s.jsonl", pair("t1"))
        (tmp_path / "file").write_text("", encoding="utf-8")
        sc = usage_scan.scan(tmp_path / "p", 1, now=NOW, cache_path=tmp_path / "file" / "c.json")
        assert (sc.cache, sc.stats["mcp__x__y"]["ok"]) == ("save failed (FileExistsError)", 1)

    def test_the_extract_is_pinned_to_the_cache_version(self, tmp_path: pathlib.Path) -> None:
        """Changing what `extract` produces means bumping `usage_scan.CACHE_VERSION`: update both here together."""
        recs = [
            json.loads(x)
            for x in delta("d1", "S", ["mcp__Srv_A__t", "Read"], failed=["c", {"name": "e"}], at="T0")
            + pair("u1", "Bash", err=True, at="T1", input={"command": "cd /w && git status"},
                   content="PreToolUse: BLOCKED: no x")
            + pair("u2", "mcp__Srv_A__t", at="T2")
        ]  # fmt: skip
        assert (usage_scan.CACHE_VERSION, extract(recs, tmp_path / "f.jsonl")) == (
            1,
            [
                ["d", "d1", "T0", "S", ["mcp__srv-a__t"], {"c": "CONNECT_TIMEOUT", "e": "?"}],
                ["c", "u1", "T1", "Bash", "git status"],
                ["r", "u1", "T1", True, "no x"],
                ["c", "u2", "T2", "mcp__srv-a__t", ""],
                ["r", "u2", "T2", False, None],
            ],
        )
