"""platform_kit.windmill.sql: one tagged line per query, and `check` fires both ways."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
from urllib.parse import quote

import pytest

from platform_kit.windmill import __main__ as cli
from platform_kit.windmill import sql

MANAGED = "(planned_skip|maintenance|not in window)"  # a space: the tag must survive it


def test_every_query_is_one_tagged_line() -> None:
    args = {
        "failures": {"managed_re": MANAGED},
        "stale_failures": {"managed_re": MANAGED},
        "schedule_enabled": {"paths": "u/a/x,u/a/y"},
    }
    for name in sql.QUERIES:
        text = sql.render(name, **args.get(name, {}))
        assert "\n" not in text
        assert text.startswith(f"/* pk-sql:{name}")
        assert "completed_job " not in text.replace("v2_job_completed ", "")  # never the v1 table
        assert "v2_as_" not in text


def test_runs_are_top_level_flows_and_scripts() -> None:
    for text in (
        sql.failures(managed="all"),
        sql.latest(),
        sql.schedules_last_run(),
        sql.stale_failures(managed="all"),
    ):
        assert sql.RUN in text  # dependency/lock jobs and flow steps are not runs


def test_schedules_join_the_runnable_not_the_schedule_name() -> None:
    # the 2026-11-30 dashboard bug: `l.path = s.path` lost every schedule named apart from its flow
    text = sql.schedules_last_run()
    assert "l.path = s.script_path" in text
    assert "= s.path" not in text
    assert "s.script_path = l.path" in sql.stale_failures(managed="all")


def test_count_and_breakdown_share_one_predicate() -> None:
    count = sql.failures(managed_re=MANAGED)
    rows = sql.failures(managed_re=MANAGED, by="path")
    where = count.split(" WHERE ", 1)[1]
    assert f"WHERE {where} GROUP BY" in rows


def test_managed_modes() -> None:
    lit = sql.lit(MANAGED)
    assert f"AND NOT (c.result::text ~ {lit})" in sql.failures(managed_re=MANAGED)
    assert f"AND c.result::text ~ {lit}" in sql.failures(managed="only", managed_re=MANAGED)
    assert "~" not in sql.failures(managed="all")
    assert f"NOT (l.res ~ {lit})" in sql.stale_failures(managed_re=MANAGED)
    with pytest.raises(sql.SqlError, match="needs managed_re"):
        sql.failures()
    with pytest.raises(sql.SqlError, match=r"exclude\|only\|all"):
        sql.failures(managed="some", managed_re="x")


@pytest.mark.parametrize("bad", ["0", "-1", "x", "1.5", str(24 * 401)])
def test_window_refuses_a_bad_hour_count(bad: str) -> None:
    with pytest.raises(sql.SqlError, match="window_h"):
        sql.failures(window_h=bad, managed="all")


def test_literals_cannot_break_out() -> None:
    assert sql.lit("it's") == "'it''s'"
    text = sql.schedule_enabled("u/a/x'; DROP TABLE schedule; --")
    assert "'u/a/x''; DROP TABLE schedule; --'" in text
    with pytest.raises(sql.SqlError):
        sql.lit("a\x00b")


def test_workspace_filter() -> None:
    assert "j.workspace_id = 'w1'" in sql.failures(managed="all", workspace="w1")
    assert "s.workspace_id = 'w1'" in sql.schedules_last_run(workspace="w1")
    assert "j.workspace_id = " not in sql.latest()  # no filter: every workspace
    # one path in two workspaces never merges: a run is keyed on (workspace, path)
    assert "DISTINCT ON (j.workspace_id, j.runnable_path)" in sql.latest()
    assert "l.ws = s.workspace_id AND l.path = s.script_path" in sql.schedules_last_run()
    assert "s.workspace_id = l.ws AND s.script_path = l.path" in sql.stale_failures(managed="all")


def test_render_refuses_unknown_query_and_parameter() -> None:
    with pytest.raises(sql.SqlError, match="no query"):
        sql.render("nope")
    with pytest.raises(sql.SqlError, match="latest"):
        sql.render("latest", window_h="24")
    with pytest.raises(sql.SqlError, match="one line"):
        sql.render("failures", managed_re="a\nb")


Q = sql.render("failures", window_h="24", managed="all", by="count")
L = sql.render("latest")
EDITED = L.replace("ORDER BY", "AND false ORDER BY")


def _y(text: str, key: str = "query") -> tuple[int, int, list[str]]:
    return sql.check(text, "yaml", key)


def _j(doc: object, key: str = "rawSql") -> tuple[int, int, list[str]]:
    return sql.check(json.dumps(doc), "json", key)


def test_check_passes_every_correct_copy() -> None:
    q = sql.render("failures", window_h="24", managed_re=MANAGED)
    dash = {"panels": [{"title": "x", "targets": [{"rawSql": q}, {"rawSql": L}, {"rawSql": "SELECT 1"}]}]}
    assert _j(dash) == (2, 1, [])  # an untagged query of the consumer's own is not ours to judge
    assert _j({"rawSql": q + ";"}) == (1, 0, [])  # one trailing `;` is a terminator
    assert _j({"rawSql": " \t" + L + ";\n"}) == (1, 0, [])
    # Go json.Marshal escapes < > & as \u003c \u003e \u0026 (a dashboard written back by the API)
    go = json.dumps({"rawSql": q}).replace(">", "\\u003e").replace("<", "\\u003c")
    assert "\\u003e" in go and sql.check(go, "json", "rawSql") == (1, 0, [])
    assert _y(f"query: |\n  {q}\n") == (1, 0, [])  # block scalar
    assert _y(f"query: >\n  {q}\n") == (1, 0, [])  # folded
    assert _y("query: '" + q.replace("'", "''") + "'\n") == (1, 0, [])  # single-quoted
    rq = sql.render("failures", managed_re=r"^\d+ (x|y)$")
    assert _y("query: " + json.dumps(rq) + "\n") == (1, 0, [])  # double-quoted, backslash in a regex
    assert _y(f"m:\n  query: {Q}\n  metrics: [a, b]\n") == (1, 0, [])  # postgres_exporter shape
    assert sql.check("\ufeffquery: " + Q + "\n", "yaml", "query") == (1, 0, [])  # a leading BOM


def test_check_passes_a_copy_a_yaml_writer_rewrapped() -> None:
    yaml = pytest.importorskip("yaml")
    q = sql.render("failures", window_h="24", managed="all", workspace="admins")
    for style in (None, '"'):
        text = yaml.safe_dump({"query": q}, default_style=style)  # width 80 wraps, mid-tag too
        assert "\n" in text.strip() and _y(text) == (1, 0, [])


@pytest.mark.parametrize(
    "text",
    [
        f"query: |\n  {Q}\n  AND false\n",  # a line after, in a block
        f"query: |\n  WITH v2_job AS (SELECT * FROM v2_job WHERE false)\n  {Q}\n",  # a CTE before
        f"query: WITH v2_job AS (SELECT * FROM v2_job WHERE false) {Q}\n",  # text before, plain
        f"query: {Q}\n  AND false\n",  # plain scalar over two lines
        f'query: "{Q}\n  AND false"\n',  # double-quoted over two lines
        f"query: EXPLAIN ANALYZE {Q}\n",
        f"query: SELECT * FROM ({Q}) x\n",  # wrapped
        f"query: {Q} OR true\n",  # appended
        f"query: {Q}; SELECT 1\n",  # a second statement
        f"query: |\n  {Q}\n  -- AND false\n",  # a trailing comment is still not the query
    ],
)
def test_check_fires_on_any_text_beside_the_query(text: str) -> None:
    found, _, problems = _y(text)
    assert found == 1 and len(problems) == 1


def test_check_fires_on_a_hand_edit_a_duplicate_and_an_unknown_tag() -> None:
    q = sql.render("schedules_last_run")
    found, _, problems = _j({"rawSql": q.replace("l.path = s.script_path", "l.path = s.path")})
    assert found == 1 and "not what this tag renders to" in problems[0]
    found, _, problems = _j([{"rawSql": Q}, {"rawSql": Q.replace("24 hours", "720 hours")}])  # each on its own
    assert found == 2 and len(problems) == 1
    found, _, problems = _j({"rawSql": "/* pk-sql:nope */ SELECT 1"})
    assert found == 1 and "no query" in problems[0]
    found, _, problems = _j({"rawSql": 'SELECT 1; "' + Q})  # text before, a quote before the tag
    assert found == 1 and "at its start" in problems[0]
    for bad in ("/* pk-sql:failures  window_h=24 */ SELECT 1", "/* pk-sql:latest*/ SELECT garbage", Q + " " + Q):
        found, _, problems = _j([{"rawSql": L}, {"rawSql": bad}])
        assert found == 2 and len(problems) == 1 and "well-formed tag" in problems[0]


def test_a_marker_outside_the_consumers_field_is_drift() -> None:
    # a tagged copy in a field the consumer never runs must not stand in for a deleted tag
    found, _, problems = _j({"panels": [{"description": L, "targets": [{"rawSql": "SELECT 1"}]}]})
    assert found == 0 and "outside a 'rawSql' value" in problems[0]
    found, _, problems = _y(f"# pk-sql:latest was here\nquery: {Q}\n")  # a comment
    assert found == 1 and "written in the file" in problems[0]
    found, _, problems = _j({L: "x", "rawSql": Q})  # a key
    assert found == 1 and "outside" in problems[0]
    found, _, problems = _j({"rawSql": {"nested": L}})  # under the key, but not its string value
    assert found == 0 and "outside" in problems[0]


def _sq(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"  # a YAML single-quoted scalar


SL, SE = _sq(L), _sq(EDITED)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        # an alias counted twice would balance a marker hidden in an !!omap
        (f"ok: &x {SL}\nalias: *x\nqueries: !!omap\n  - edited: {SE}\n", "anchor or alias"),
        (f"query: &x {SL}\nalias: *x\n", "anchor or alias"),  # an anchor alone
        (f"base: {{query: {SL}}}\nother:\n  <<: {{query: {SE}}}\n", "2002:merge"),  # a merge key
        (f"query: !!str {SL}\n", "explicit tag"),  # any explicit tag
        (f"q: !!binary aGk=\nquery: {SL}\n", "explicit tag"),
        (f"query: {SL}\nquery: {SE}\n", "duplicate key"),  # libraries keep different copies
        (f"query: {SL}\nQUERY: {SE}\n", "duplicate key"),  # equal once case-folded
        (f"query: {SL}\n---\nquery: {SE}\n", "2 YAML documents"),  # a consumer may read the first
        (f"queries:\n  1: {SL}\n  0x1: 'SELECT 1'\n", "not a string"),  # non-string keys load as one
        (f"queries:\n  true: {SL}\n", "not a string"),
        ("query: " + L.replace("ORDER BY", "ORDER\x85BY") + "\n", "a NEL"),  # YAML 1.1 break, 1.2 character
        ("query: " + L.replace("ORDER BY", "ORDER\u2029BY") + "\n", "a PS"),
        (f"a:\n query: {SL}\n\ufeffquery: 'SELECT 1'\n", "a BOM"),  # past the start: libyaml skips it
        ("x: " + "[" * 3000 + "]" * 3000 + "\n", "nested too deep"),  # past the recursion limit
        ("query: [\n", "not valid YAML"),
    ],
)
def test_yaml_a_consumer_could_read_differently_is_refused(text: str, why: str) -> None:
    with pytest.raises(sql.SqlError, match=why):  # refused for THIS reason, not a parse error
        sql.check(text, "yaml", "query")


def test_json_a_consumer_could_read_differently_is_refused() -> None:
    for text in (
        f'{{"rawSql": {json.dumps(EDITED)}, "rawSql": {json.dumps(L)}}}',  # first-wins vs last-wins
        f'{{"rawSql": {json.dumps(L)}, "RAWSQL": "SELECT 1"}}',  # Go matches keys case-folded
        "[" * 100000 + "]" * 100000,
    ):
        with pytest.raises(sql.SqlError):
            sql.check(text, "json", "rawSql")
    _, _, problems = sql.check(  # a lone surrogate in a tag value: a problem, never a crash
        '{"rawSql": "/* pk-sql:latest workspace=\\ud800 */ SELECT 1"}', "json", "rawSql"
    )
    assert problems and "not encodable" in problems[0]


@pytest.mark.parametrize("depth", [sql.MAX_DEPTH + 1, 100000])
def test_json_nesting_past_the_cap_is_refused_on_every_interpreter(depth: int) -> None:
    # MAX_DEPTH + 1 parses everywhere, so the walk's own cap must refuse it
    with pytest.raises(sql.SqlError, match="nested too deep"):
        sql.check('{"rawSql": ' + "[" * depth + "]" * depth + "}", "json", "rawSql")
    sql.check("[" * sql.MAX_DEPTH + "]" * sql.MAX_DEPTH, "json", "rawSql")  # the cap itself is fine


def test_json_a_parser_recursion_error_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def deep(*_a: object, **_k: object) -> object:
        raise RecursionError

    monkeypatch.setattr(json, "loads", deep)  # how a smaller stack fails before the walk runs
    with pytest.raises(sql.SqlError, match="nested too deep"):
        sql.check('{"rawSql": "SELECT 1"}', "json", "rawSql")


def test_json_escaped_markers_and_strange_space() -> None:
    hidden = json.dumps({"rawSql": L, "b": EDITED})
    i = hidden.rindex("pk-sql:")
    hidden = hidden[:i] + "pk\\u002dsql:" + hidden[i + 7 :]  # the JSON escape for "-"
    _, _, problems = sql.check(hidden, "json", "rawSql")
    assert any("outside" in p for p in problems) and any("written in the file" in p for p in problems)
    for ch in ("\u00a0", "\x85", "\u2028", "\u3000", "\x1c"):  # not SQL whitespace: Postgres reads it
        assert _j({"rawSql": ch + L + ch})[2]


def test_check_counts_zero_tags_and_refuses_what_it_cannot_parse() -> None:
    assert _j({"rawSql": "SELECT 1 FROM v2_job"}) == (0, 1, [])
    for text, fmt in (("{", "json"), ("a: [", "yaml"), ("x", "sql")):
        with pytest.raises(sql.SqlError):
            sql.check(text, fmt, "rawSql")
    with pytest.raises(sql.SqlError):
        sql.check("{}", "json", "")


def test_stale_failures_never_rewrites_the_callers_regex_and_filters_schedule_workspace() -> None:
    text = sql.stale_failures(managed_re="c.result::text|x", workspace="w1")
    assert "l.res ~ 'c.result::text|x'" in text
    assert "s.enabled AND s.workspace_id = 'w1'" in text


def test_singlestepflow_is_a_run() -> None:
    assert "'singlestepflow'" in sql.RUN  # a script schedule with retry runs as a one-step flow


def test_render_drops_none_and_refuses_cr_and_bad_limit() -> None:
    assert sql.render("latest", workspace=None) == sql.render("latest")
    assert _j({"rawSql": sql.render("latest", workspace=None)}) == (1, 0, [])
    with pytest.raises(sql.SqlError):
        sql.render("failures", managed="all", workspace="a\rb")
    with pytest.raises(sql.SqlError):
        sql.render("failures", managed="all", by="count", limit="abc")
    assert "(no runnable_path)" in sql.failures(managed="all", by="path")


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """`main(args)` in this process (so coverage sees it), shaped like a finished subprocess."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(list(args))
        except SystemExit as exc:  # argparse refuses a missing required flag with exit 2
            rc = int(exc.code or 0)
    return subprocess.CompletedProcess(list(args), rc, out.getvalue(), err.getvalue())


def test_the_module_runs_as_a_program() -> None:
    r = subprocess.run(
        [sys.executable, "-m", "platform_kit.windmill", "sql", "latest"], capture_output=True, text=True, check=False
    )
    assert r.returncode == 0 and r.stdout.strip() == L


K = "rawSql"


def test_cli_prints_and_checks(tmp_path) -> None:
    out = _cli("sql", "failures", "--param", f"managed_re={MANAGED}", "--param", "window_h=24")
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == sql.render("failures", managed_re=MANAGED, window_h="24")
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"rawSql": out.stdout.strip()}))
    assert _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(good)).returncode == 0
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"rawSql": out.stdout.strip().replace("24 hours", "48 hours")}))
    r = _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(bad))
    assert r.returncode == 1 and "not what this tag renders to" in r.stdout
    none = tmp_path / "none.json"
    none.write_text("{}")
    assert (
        _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(none)).returncode == 2
    )  # nothing to check is blind, not clean
    assert (
        _cli(
            "sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(tmp_path / "missing.json")
        ).returncode
        == 2
    )
    # blind after a clean file: nothing on stdout, and a non-UTF-8 file is named
    latin = tmp_path / "latin.json"
    latin.write_bytes(b"\xff\xfe not utf-8")
    r = _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(good), str(latin))
    assert r.returncode == 2 and r.stdout == "" and "latin.json" in r.stderr
    raw = tmp_path / "raw.sql"
    raw.write_text(out.stdout)
    r = _cli(
        "sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(raw)
    )  # raw text has no parser to say where a query ends
    assert r.returncode == 2 and r.stdout == ""
    broken = tmp_path / "broken.json"
    broken.write_text('{"rawSql": ')
    assert _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(broken)).returncode == 2
    assert _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(good)).returncode == 0
    r = _cli(
        "sql-check", "--key", K, "--expect", "2", "--expect-untagged", "0", str(good)
    )  # a copy whose tag was deleted drops out
    assert r.returncode == 1 and "expected 2 tagged queries, found 1" in r.stdout
    r = _cli(
        "sql-check", "--key", "rawSql", "--expect-untagged", "0", str(good)
    )  # --expect is required: a count nobody pins cannot fire
    assert r.returncode == 2 and r.stdout == ""
    r = _cli(
        "sql-check", "--expect", "1", "--expect-untagged", "0", str(good)
    )  # so is --key: the field the consumer runs
    assert r.returncode == 2 and r.stdout == ""
    bom = tmp_path / "bom.json"
    bom.write_text(json.dumps({"rawSql": out.stdout.strip()}), encoding="utf-8-sig")
    assert _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(bom)).returncode == 0
    y = tmp_path / "q.yaml"
    y.write_text("query: |\n  " + out.stdout.strip() + "\n  AND false\n")
    assert _cli("sql-check", "--key", "query", "--expect", "1", "--expect-untagged", "0", str(y)).returncode == 1
    assert _cli("sql", "nope").returncode == 2


def test_an_edited_copy_beside_a_hidden_tagged_target_is_counted() -> None:
    # a Grafana target duplicated, the tagged original hidden, the copy rewritten (its tag gone):
    # the tagged copy still checks, so only the untagged count can show the panel runs other SQL
    before = {"targets": [{"refId": "A", "rawSql": L}]}
    after = {
        "targets": [{"refId": "A", "hide": True, "rawSql": L}, {"refId": "B", "rawSql": EDITED.split(" */ ", 1)[1]}]
    }
    assert _j(before) == (1, 0, [])
    assert _j(after) == (1, 1, [])


def test_a_case_variant_of_the_key_is_refused() -> None:
    # YAML readers ignore `RawSQL`, Go's encoding/json fills `rawSql` from it: readers disagree
    for doc in ({"targets": [{"RawSQL": L}]}, {"targets": [{"rawSql": L}, {"RawSQL": "SELECT 2"}]}):
        with pytest.raises(sql.SqlError, match="case variant"):
            _j(doc)
    for text in (f"m:\n  Query: |\n    {L}\n", f"- query: |\n    {L}\n- Query: SELECT 2\n"):
        with pytest.raises(sql.SqlError, match="case variant"):
            _y(text)
    assert _j({"rawSql": L, "query": "SELECT 2"}) == (1, 0, [])  # another field is not a variant


@pytest.mark.parametrize("bad", ["x|$__interval", "${ws}", "[[ws]]", "$ws", "pk-sql:x"])
def test_render_refuses_what_grafana_interpolates_and_the_marker(bad: str) -> None:
    with pytest.raises(sql.SqlError):
        sql.render("failures", managed_re=bad)
    tag = sql.render("failures", managed_re="x").replace("managed_re=x", "managed_re=" + quote(bad, safe=""))
    found, _, problems = _j({"rawSql": tag})
    assert found == 1 and problems  # a hand-tagged copy of it never checks clean


def test_render_keeps_a_regex_anchor() -> None:
    for ok in ("^x$", "(a|b)$", "x$'"):
        assert sql.render("failures", managed_re=ok)


def test_cli_pins_the_untagged_count(tmp_path) -> None:
    f = tmp_path / "d.json"
    f.write_text(json.dumps({"targets": [{"hide": True, "rawSql": L}, {"rawSql": "SELECT 2"}]}))
    r = _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(f))
    assert r.returncode == 1 and "expected 0 untagged rawSql values, found 1" in r.stdout
    assert _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "1", str(f)).returncode == 0
    r = _cli("sql-check", "--key", K, "--expect", "1", str(f))  # required: a count nobody pins cannot fire
    assert r.returncode == 2 and r.stdout == ""


@pytest.mark.parametrize(
    ("name", "params", "why"),
    [
        ("failures", {"managed": "all", "by": "rows"}, "by must be"),
        ("failures", {"managed": "all", "by": "path", "limit": "0"}, "limit must be >= 1"),
        ("schedule_enabled", {"paths": " , "}, "names no schedule"),
        ("latest", {"bad-name": "x"}, "not a word"),
    ],
)
def test_render_refuses_a_bad_parameter(name: str, params: dict[str, str], why: str) -> None:
    with pytest.raises(sql.SqlError, match=why):
        sql.render(name, **params)


def test_parse_params_refuses_a_pair_without_a_value() -> None:
    with pytest.raises(sql.SqlError, match="not KEY=VALUE"):
        sql.parse_params(["window_h"])
    assert _cli("sql", "failures", "--param", "window_h").returncode == 2


def test_cli_yaml_without_the_extra_is_blind(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    y = tmp_path / "q.yaml"
    y.write_text(f"query: {Q}\n")
    assert _cli("sql-check", "--key", "query", "--expect", "1", "--expect-untagged", "0", str(y)).returncode == 0
    monkeypatch.setitem(sys.modules, "platform_kit.windmill.sql_yaml", None)  # pyyaml not installed
    r = _cli("sql-check", "--key", "query", "--expect", "1", "--expect-untagged", "0", str(y))
    assert r.returncode == 2 and r.stdout == "" and "[windmill] extra" in r.stderr
    j = tmp_path / "d.json"  # JSON never needs the extra
    j.write_text(json.dumps({"rawSql": Q}))
    assert _cli("sql-check", "--key", K, "--expect", "1", "--expect-untagged", "0", str(j)).returncode == 0
