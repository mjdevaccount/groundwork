"""The ToolSearch meter: each search's outcome, the cache, the budget, the counts and the findings."""

from __future__ import annotations

import argparse
import json
import os
import time
from typing import TYPE_CHECKING, Any

import pytest

from mcp_catalog import toolsearch, toolsearch_scan, usage
from mcp_catalog.toolsearch_scan import classify, scan_searches
from mcp_catalog.usage_scan import parse_records

if TYPE_CHECKING:
    import pathlib

NOW = time.time()
T = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - 3600))
OLD = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - 40 * 86400))
LOKI, PROM, ALERTS = "mcp__metrics__query_logs", "mcp__metrics__query_series", "mcp__metrics__list_alerts"
RULES = "mcp__metrics__get_rules"


def search(uid: str, query: str, matched: list[str] | None, err: bool = False, at: str = T) -> list[str]:
    """A ToolSearch call and its result (`matched` None: no result in the file)."""
    use = {"type": "tool_use", "id": uid, "name": "ToolSearch", "input": {"query": query, "max_results": 5}}
    lines = [json.dumps({"timestamp": at, "type": "assistant", "message": {"content": [use]}})]
    if matched is not None:
        refs = [{"type": "tool_reference", "tool_name": n} for n in matched]
        res = {"type": "tool_result", "tool_use_id": uid, "is_error": err, "content": refs}
        lines.append(json.dumps({"timestamp": at, "type": "user", "message": {"content": [res]}}))
    return lines


def call(uid: str, name: str, at: str = T) -> list[str]:
    use = {"type": "tool_use", "id": uid, "name": name, "input": {}}
    res = {"type": "tool_result", "tool_use_id": uid, "content": "x"}
    return [
        json.dumps({"timestamp": at, "type": "assistant", "message": {"content": [use]}}),
        json.dumps({"timestamp": at, "type": "user", "message": {"content": [res]}}),
    ]


def served(*names: str) -> list[str]:
    att = {"type": "deferred_tools_delta", "addedNames": list(names)}
    return [json.dumps({"timestamp": T, "type": "attachment", "attachment": att})]


def prompt(text: str = "next") -> list[str]:
    return [json.dumps({"timestamp": T, "type": "user", "message": {"content": text}})]


def events(lines: list[str]) -> list[dict[str, Any]]:
    return classify(parse_records((x.encode() for x in lines), toolsearch_scan._MARKERS))


def one(lines: list[str]) -> dict[str, Any]:
    (ev,) = events(lines)
    return ev


DEFERRED = served(LOKI, PROM, ALERTS, "Monitor")


class TestClassify:
    def test_a_matched_tool_called_later_is_called(self) -> None:
        ev = one(DEFERRED + search("s", "logs query", [LOKI, PROM]) + call("c", "Bash") + call("d", LOKI))
        assert (ev["kind"], ev["outcome"], ev["used"], ev["wanted"]) == ("keyword", "called", LOKI, None)

    def test_a_search_that_matches_nothing_is_zero_and_names_what_was_wanted(self) -> None:
        lines = DEFERRED + search("s", "loki", []) + search("t", f"select:{LOKI}", [LOKI]) + call("d", LOKI)
        zero, sel = events(lines)
        assert (zero["outcome"], zero["wanted"], zero["research"]) == ("zero", LOKI, True)
        assert (sel["kind"], sel["outcome"], sel["research"]) == ("select", "called", False)

    def test_a_wrong_match_then_another_deferred_tool_is_a_miss(self) -> None:
        lines = DEFERRED + search("s", "log lines", [PROM]) + search("t", f"select:{LOKI}", [LOKI]) + call("d", LOKI)
        miss = events(lines + call("e", PROM))[0]  # a later call of the wrong match does not mask the miss
        assert (miss["outcome"], miss["wanted"], miss["research"], miss["used"]) == ("miss", LOKI, True, PROM)

    def test_a_match_nobody_calls_is_unused(self) -> None:
        ev = one(DEFERRED + search("s", "alerts", [ALERTS]) + call("b", "Bash"))
        assert (ev["outcome"], ev["wanted"], ev["research"]) == ("unused", None, False)

    def test_a_select_load_is_never_a_miss(self) -> None:
        ev = one(DEFERRED + search("s", "select:Monitor", ["Monitor"]) + call("d", LOKI))
        assert (ev["outcome"], ev["wanted"]) == ("unused", None)

    def test_the_wanted_tool_is_looked_for_in_the_same_turn_only(self) -> None:
        ev = one(DEFERRED + search("s", "log lines", [PROM]) + prompt() + call("d", LOKI))
        assert (ev["outcome"], ev["wanted"]) == ("unused", None)
        # a tool result is not a prompt, and neither is a meta record
        meta = [json.dumps({"timestamp": T, "type": "user", "isMeta": True, "message": {"content": "m"}})]
        assert one(DEFERRED + search("s", "log lines", [PROM]) + meta + call("d", LOKI))["outcome"] == "miss"

    def test_a_tool_loaded_before_is_not_wanted_and_a_start_tool_is_never_deferred(self) -> None:
        lines = DEFERRED + search("a", f"select:{LOKI}", [LOKI]) + search("s", "series", [PROM]) + call("d", LOKI)
        assert events(lines)[1]["outcome"] == "unused"
        assert one(DEFERRED + search("s", "x", [PROM]) + call("d", "mcp__startup__tool"))["outcome"] == "unused"

    def test_no_result_is_unknown_and_an_error_result_is_error(self) -> None:
        assert one(search("s", "x", None))["outcome"] == "unknown"
        assert one(search("s", "x", [PROM], err=True))["outcome"] == "error"

    def test_the_result_copy_carries_the_matches_when_the_blocks_do_not(self) -> None:
        use = {"type": "tool_use", "id": "s", "name": "ToolSearch", "input": {"query": "select:Monitor"}}
        res = {"type": "tool_result", "tool_use_id": "s", "content": "loaded"}
        copy = {
            "timestamp": T,
            "type": "user",
            "toolUseResult": {"matches": ["Monitor"]},
            "message": {"content": [res]},
        }
        lines = [
            json.dumps({"timestamp": T, "type": "assistant", "message": {"content": [use]}}),
            json.dumps(copy),
            *call("m", "Monitor"),
        ]
        assert one(lines)["outcome"] == "called"

    def test_a_repeated_record_is_one_search(self) -> None:
        lines = search("s", "x", [PROM]) + search("s", "x", [PROM]) + call("d", PROM)
        assert len(events(lines)) == 1


class TestScan:
    def write(self, d: pathlib.Path, name: str, lines: list[str], age_days: float = 0) -> pathlib.Path:
        p = d / "proj" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines), encoding="utf-8")
        t = NOW - 60 - age_days * 86400
        os.utime(p, (t, t))
        return p

    def test_window_dedup_and_a_file_without_searches(self, tmp_path: pathlib.Path) -> None:
        self.write(tmp_path, "a.jsonl", search("s", "x", [PROM]) + search("o", "x", [PROM], at=OLD))
        self.write(tmp_path, "b.jsonl", search("s", "x", [PROM]) + call("d", PROM), age_days=0.5)
        self.write(tmp_path, "c.jsonl", call("d", PROM))
        self.write(tmp_path, "gone.jsonl", search("g", "x", [PROM]), age_days=40)
        sc = scan_searches(tmp_path, 30, now=NOW)
        # the newest file owns the shared search; the 40-day-old record and file are out of the window
        assert [(e["id"], e["outcome"]) for e in sc.events] == [("s", "unused")]
        assert (sc.files, sc.read, sc.cached, sc.pending, sc.cache) == (3, 3, 0, 0, "none")

    def test_an_unchanged_file_is_not_read_again(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cache = tmp_path / "cache" / "ts.json"
        a = self.write(tmp_path, "a.jsonl", search("s", "x", [PROM]) + call("d", PROM))
        first = scan_searches(tmp_path, 30, now=NOW, cache_path=cache)
        assert (first.read, first.cache) == (1, "new")
        monkeypatch.setattr(toolsearch_scan, "read_file", lambda p: pytest.fail(f"re-read {p}"))
        again = scan_searches(tmp_path, 30, now=NOW, cache_path=cache)
        assert (again.read, again.cached, again.cache, again.events) == (0, 1, None, first.events)
        monkeypatch.undo()
        self.write(tmp_path, "a.jsonl", [*a.read_text(encoding="utf-8").splitlines(), *search("t", "y", [])])
        grown = scan_searches(tmp_path, 30, now=NOW, cache_path=cache)
        assert (grown.read, len(grown.events)) == (1, 2)

    def test_a_bad_cache_is_reset_never_a_crash(self, tmp_path: pathlib.Path) -> None:
        cache = tmp_path / "ts.json"
        self.write(tmp_path, "a.jsonl", search("s", "x", []))
        for body, why in (
            ("{nope", "reset (JSONDecodeError)"),
            ('{"version": 0, "files": {}}', "reset (another version)"),
        ):
            cache.write_text(body, encoding="utf-8")
            sc = scan_searches(tmp_path, 30, now=NOW, cache_path=cache)
            assert (sc.cache, sc.read, len(sc.events)) == (why, 1, 1)
        assert json.loads(cache.read_text(encoding="utf-8"))["version"] == toolsearch_scan.CACHE_VERSION

    def test_the_budget_leaves_files_pending_and_the_next_run_finishes(self, tmp_path: pathlib.Path) -> None:
        cache = tmp_path / "ts.json"
        for i in range(3):
            self.write(tmp_path, f"f{i}.jsonl", search(f"s{i}", "x", []), age_days=i / 10)
        ticks = iter(range(100))
        sc = scan_searches(tmp_path, 30, now=NOW, cache_path=cache, budget_s=1.5, clock=lambda: float(next(ticks)))
        assert (sc.read, sc.pending, [e["id"] for e in sc.events]) == (1, 2, ["s0"])
        done = scan_searches(tmp_path, 30, now=NOW, cache_path=cache)
        assert (done.read, done.cached, done.pending, len(done.events)) == (2, 1, 0, 3)

    def test_an_unreadable_file_is_counted(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.write(tmp_path, "a.jsonl", search("s", "x", []))

        def boom(p: pathlib.Path) -> list[dict[str, Any]]:
            raise PermissionError(p)

        monkeypatch.setattr(toolsearch_scan, "read_file", boom)
        sc = scan_searches(tmp_path, 30, now=NOW)
        assert (sc.unreadable, sc.read, sc.events) == (1, 0, [])


def corpus() -> list[dict[str, Any]]:
    lines = [*DEFERRED, *served(RULES)]
    lines += search("k1", "log lines", [PROM]) + search("k2", f"select:{LOKI}", [LOKI]) + call("c1", LOKI)
    lines += prompt() + search("k3", "alert list", []) + call("c2", ALERTS)
    lines += prompt() + search("k4", "alert rules", [ALERTS]) + call("c3", ALERTS)
    lines += prompt() + search("k5", "Log  Lines", [ALERTS]) + call("c4", RULES)
    lines += prompt() + search("s1", f"select:Monitor,{PROM},mcp__gone__tool", ["Monitor", PROM]) + call("c5", PROM)
    return events(lines)


class TestSummary:
    def test_rates_servers_terms_and_missed_queries(self) -> None:
        rep = toolsearch.summarize(corpus())
        kw, sel = rep["keyword"], rep["select"]
        assert (kw["searches"], kw["rated"], kw["hit_rate"], kw["miss_rate"]) == (4, 4, 0.25, 0.75)
        assert kw["outcomes"]["miss"] == 2 and kw["outcomes"]["zero"] == 1
        assert (sel["searches"], sel["hit_rate"], sel["not_found"]) == (2, 1.0, [("mcp__gone__tool", 1)])
        metrics = next(r for r in rep["servers"] if r["server"] == "metrics")
        assert (metrics["missed"], metrics["called"]) == (3, 3)
        assert rep["terms"][0] == {"term": "lines", "searches": 2, "called": 0, "missed": 2, "unused": 0}
        assert rep["missed_queries"][0] == {"query": "log lines", "n": 2, "wanted": LOKI}
        assert rep["newest"] == T

    def test_nothing_to_rate_is_unknown_not_zero(self) -> None:
        rep = toolsearch.summarize([])
        assert (rep["keyword"]["hit_rate"], rep["select"]["miss_rate"], rep["newest"]) == (None, None, None)
        assert toolsearch.judge({**rep, "window_days": 30}, miss_rate_max=0.1, unused_rate_max=0.1) == []

    def test_judge_only_against_the_thresholds_given(self) -> None:
        rep = {**toolsearch.summarize(corpus()), "window_days": 30, "unreadable": 0}
        assert toolsearch.judge(rep) == []
        assert toolsearch.judge(rep, miss_rate_max=0.5) == []  # 4 rated < MIN_RATED
        (f,) = toolsearch.judge(rep, miss_rate_max=0.5, min_rated=4)
        assert "missed 75% of 4 in 30d" in f and "'log lines'" in f
        (g,) = toolsearch.judge({**rep, "unreadable": 2})
        assert "2 transcript(s) unreadable" in g

    def test_terms_and_requested(self) -> None:
        assert toolsearch.terms("+slack Send a slack-msg") == ["slack", "send", "msg"]
        assert toolsearch_scan.requested("select:A, mcp__X_Y__t,") == ["A", "mcp__x-y__t"]


class TestNotFound:
    """`not_found` is computed from the full query and match list, never the capped copies."""

    def test_a_select_cut_at_query_cap_counts_no_fragment(self) -> None:
        names = [f"mcp__server_number_{i:02d}__some_long_tool_name" for i in range(8)]
        q = "select:" + ",".join(names)
        assert len(q) > toolsearch_scan.QUERY_CAP
        ev = one(search("s", q, names) + call("c", names[0]))
        assert len(ev["query"]) == toolsearch_scan.QUERY_CAP and ev["not_found"] == []
        assert toolsearch.summarize([ev])["select"]["not_found"] == []

    def test_a_name_past_match_cap_is_not_missing(self) -> None:
        names = [f"mcp__s__t{i}" for i in range(toolsearch_scan.MATCH_CAP + 5)]
        ev = one(search("s", "select:" + ",".join(names), names) + call("c", names[-1]))
        assert len(ev["matched"]) == toolsearch_scan.MATCH_CAP and ev["not_found"] == []

    def test_a_name_really_missing_is_still_counted_and_keyword_has_none(self) -> None:
        sel = one(search("s", f"select:{LOKI},mcp__gone__x", [LOKI]))
        kw = one(search("k", "gone x", [LOKI]))
        assert sel["not_found"] == ["mcp__gone__x"] and kw["not_found"] == []

    def test_an_errored_select_reports_nothing_not_found(self) -> None:
        assert one(search("s", "select:mcp__gone__x", [], err=True))["not_found"] == []


class TestCli:
    def args(self, tmp_path: pathlib.Path, **kw: Any) -> argparse.Namespace:
        p = argparse.ArgumentParser()
        usage.add_arguments(p)
        argv = ["--projects", str(tmp_path / "projects"), "--claude-config", str(tmp_path / "none.json"),
                "--desktop-config", str(tmp_path / "none2.json"), "--days", "30"]  # fmt: skip
        for k, v in kw.items():
            argv += [f"--{k.replace('_', '-')}"] + ([] if v is True else [str(v)])
        return p.parse_args(argv)

    def test_usage_toolsearch_json_and_table(self, tmp_path: pathlib.Path) -> None:
        d = tmp_path / "projects" / "p"
        d.mkdir(parents=True)
        lines = DEFERRED + search("k", "log lines", [PROM]) + search("t", f"select:{LOKI}", [LOKI]) + call("c", LOKI)
        (d / "s.jsonl").write_text("\n".join(lines), encoding="utf-8")
        got: list[str] = []
        cache = tmp_path / "c.json"
        rc = usage.main(self.args(tmp_path, json=True, toolsearch=True, toolsearch_cache=cache), got.append)
        ts = json.loads(got[0])["toolsearch"]
        assert rc in (0, 1) and ts["keyword"]["outcomes"]["miss"] == 1 and ts["complete"] is True
        assert ts["cache"] == "new" and cache.exists()
        lines_out: list[str] = []
        usage.main(self.args(tmp_path, toolsearch=True, toolsearch_miss_max=0.5), lines_out.append)
        text = "\n".join(lines_out)
        assert "ToolSearch, 30d: 2 search(es)" in text and "missed x1: 'log lines' -> wanted" in text

    def test_without_the_flag_there_is_no_toolsearch_key(self, tmp_path: pathlib.Path) -> None:
        d = tmp_path / "projects" / "p"
        d.mkdir(parents=True)
        (d / "s.jsonl").write_text("\n".join(call("c", PROM)), encoding="utf-8")
        got: list[str] = []
        usage.main(self.args(tmp_path, json=True), got.append)
        assert "toolsearch" not in json.loads(got[0])


class TestEdges:
    def test_unrated_unused_and_wantless_rows(self) -> None:
        lines = [*DEFERRED, *search("u", "alert feed", [ALERTS]), *call("b", "Bash")]
        lines += [*prompt(), *search("z", "nothing here", [])]
        lines += [*prompt(), *search("k", "lost", None), *search("s", "select:Monitor", None)]
        rep = toolsearch.summarize(events(lines))
        assert rep["keyword"]["outcomes"] == {"called": 0, "unused": 1, "miss": 0, "zero": 1, "unknown": 1, "error": 0}
        assert rep["select"]["rated"] == 0 and rep["select"]["not_found"] == []
        metrics = next(r for r in rep["servers"] if r["server"] == "metrics")
        assert (metrics["unused"], metrics["missed"]) == (1, 0)
        assert rep["missed_queries"] == [{"query": "nothing here", "n": 1, "wanted": None}]
        assert [t["term"] for t in rep["terms"]] == ["here", "nothing"]

    def test_the_unused_finding_and_the_printed_not_found(self) -> None:
        rep = {**toolsearch.summarize(corpus()), "window_days": 7, "unreadable": 0}
        rep["select"] = {**rep["select"], "rated": 20, "outcomes": {**rep["select"]["outcomes"], "unused": 5}}
        (f,) = toolsearch.judge(rep, unused_rate_max=0.2)
        assert "loads unused 25% of 20 in 7d" in f
        out: list[str] = []
        full = {**rep, "files": 1, "read": 1, "cached": 0, "pending": 0, "complete": True, "elapsed_s": 0.1}
        toolsearch.print_report(full, out.append)
        assert "  select not found: mcp__gone__tool x1" in out

    def test_a_non_object_block_is_skipped(self) -> None:
        rec = {"timestamp": T, "type": "assistant", "message": {"content": ["tool_use", 3]}}
        assert one([json.dumps(rec), *search("s", "x", [])])["outcome"] == "zero"

    def test_a_cache_write_that_fails_leaves_no_temp_file(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(src: str, dst: object) -> None:
            raise PermissionError(dst)

        monkeypatch.setattr("mcp_catalog.toolsearch_scan.os.replace", refuse)
        with pytest.raises(PermissionError):
            toolsearch_scan._save_cache(tmp_path / "c" / "ts.json", {})
        assert list((tmp_path / "c").iterdir()) == []
