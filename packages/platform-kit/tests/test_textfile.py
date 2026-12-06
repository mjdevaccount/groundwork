"""platform_kit.textfile: the lenient reader, the strict checker (one fixture per shape the collector
drops a whole file for), the atomic 0644 writer, and `put` proven against a fake exporter both ways."""

from __future__ import annotations

import hashlib
import math
import os
from typing import TYPE_CHECKING

import pytest

from platform_kit import textfile as tf

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

TEXT = "\n".join(
    [
        "# HELP app_x a help line",
        "# TYPE app_x gauge",
        'app_x{daemon="svc",kind="probe"} 3',
        'app_x{kind="a,b",note="say \\"hi\\"\\\\"} 1.5',
        "app_x{} NaN",
        "app_y 7 1730000000000",
        'app_x{kind="z"} garbage',
        "app_x{broken} 1",
        "",
        "not a sample line at all !!",
    ]
)


def test_parse_reads_quoted_commas_escapes_and_nan() -> None:
    rows = tf.parse(TEXT, names=["app_x"])
    assert [r[1] for r in rows[:2]] == [{"daemon": "svc", "kind": "probe"}, {"kind": "a,b", "note": 'say "hi"\\'}]
    assert [r[2] for r in rows[:2]] == [3.0, 1.5]
    assert len(rows) == 4 and math.isnan(rows[2][2]) and rows[2][1] == {}
    assert math.isnan(rows[3][2])  # a non-float value is blind, never 0
    assert tf.parse(TEXT, names=["app_y"]) == [("app_y", {}, 7.0)]
    assert [r[0] for r in tf.parse(TEXT, prefix="app_y")] == ["app_y"]
    assert len(tf.parse(TEXT)) == 5  # the malformed label body is skipped
    assert tf.parse("") == []


def test_malformed_names_each_bad_line() -> None:
    assert tf.malformed(TEXT) == [
        "line 6: client-side timestamp (node_exporter skips the whole file)",
        "line 7: value 'garbage' is not a float",
        "line 8: malformed label set",
        "line 10: not a sample",
    ]
    ok = '# c\n# HELP app_a a\n# TYPE app_a gauge\n\napp_a 1\napp_b{x="y"} +Inf\napp_b{x="z"} NaN\n'
    assert tf.malformed(ok) == []
    assert tf.malformed("# TYPE app_c counter\napp_c_total 1\n") == []


@pytest.mark.parametrize(
    ("why", "body"),
    [
        ("carriage return", "# TYPE app_a gauge\r\napp_a 1\r\n"),
        ("second TYPE", "# TYPE app_a gauge\n# TYPE app_a gauge\napp_a 1\n"),
        ("after its samples", "app_a 1\n# TYPE app_a gauge\n"),
        ("unknown metric type", "# TYPE app_a gaugee\napp_a 1\n"),
        ("client-side timestamp", "app_a 1 1730000000000\n"),
        ("not a float", "app_a 1_000\n"),
        ("duplicate series", 'app_a{k="v"} 1\napp_a{k="v"} 2\n'),
        ("second HELP", "# HELP app_a x\n# HELP app_a y\napp_a 1\n"),
        ("invalid escape", "# HELP app_a a\\tb\napp_a 1\n"),
        ("invalid escape", "# HELP app_a ends in \\\napp_a 1\n"),
    ],
)
def test_malformed_fires_on_every_shape_the_collector_drops(why: str, body: str) -> None:
    assert any(why in g for g in tf.malformed(body)), tf.malformed(body)


def test_malformed_passes_the_escapes_help_may_carry() -> None:
    assert tf.malformed('# HELP app_a a \\\\ b \\n c \\" d\napp_a 1\n') == []


def test_families_and_escape() -> None:
    assert tf.families('# HELP node_x h\napp_a{k="v"} 1\n# plain\n') == {"node_x", "app_a"}
    assert tf.escape_label('a\\b"c\nd') == 'a\\\\b\\"c\\nd'
    line = f'app_e{{v="{tf.escape_label(chr(34) + chr(10))}"}} 1'
    assert tf.parse(line)[0][1] == {"v": '"\n'}  # escape and parse round-trip


def test_write_is_atomic_0644_lf_and_strict(tmp_path: Path) -> None:
    p = tf.write(tmp_path, "a.prom", "app_a 1")
    assert p.read_bytes() == b"app_a 1\n"
    if os.name == "posix":
        assert p.stat().st_mode & 0o777 == 0o644
    assert [q.name for q in tmp_path.iterdir()] == ["a.prom"]  # no temp file left behind
    for bad_name in ("../a.prom", "a.txt", "sub/a.prom", ".a.prom"):
        with pytest.raises(ValueError, match="bare"):
            tf.write(tmp_path, bad_name, "app_a 1\n")
    with pytest.raises(ValueError, match="not valid"):
        tf.write(tmp_path, "a.prom", "app_a 1 17\n")
    assert p.read_bytes() == b"app_a 1\n"  # a refused write changes nothing
    tf.write(tmp_path, "a.prom", "app_a 1 17\n", check=False)  # the caller may opt out


GOOD = '# HELP push_x x\n# TYPE push_x gauge\npush_x{s="a"} 3\n'


def _serves(*names: str) -> Callable[[str], str]:
    """A fake exporter that serves exactly these files' mtimes."""

    def fetch(_u: str) -> str:
        return "".join(f'node_textfile_mtime_seconds{{file="/host/textfile/{n}"}} 1\n' for n in names)

    return fetch


def _judge(d: Path) -> Callable[[str], str]:
    """A fake exporter that serves every pushed file on disk AND its series."""

    def fetch(_u: str) -> str:
        files = sorted(d.glob("push_*.prom"))
        return _serves(*[p.name for p in files])(_u) + "".join(p.read_text() for p in files)

    return fetch


def _put(d: Path, name: str, text: str, fetch) -> tf.Put:
    return tf.put(d, name, text, exporter_url="http://exporter.invalid/metrics", prefix="push_", fetch=fetch)


def test_put_served_writes_and_prints_the_receipt(tmp_path: Path) -> None:
    got = _put(tmp_path, "push_a.prom", GOOD, _judge(tmp_path))
    assert got.rc == 0, got.message
    assert f"sha256={hashlib.sha256(GOOD.encode()).hexdigest()} served" in got.message
    assert (tmp_path / "push_a.prom").read_text() == GOOD


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("other.prom", GOOD),  # outside the pusher's prefix
        ("push_../x.prom", GOOD),
        ("push_a.txt", GOOD),
        ("push_b.prom", "  \n"),  # an empty push never blanks a file
        ("push_c.prom", GOOD + "push_y{s=a} 1\n"),  # malformed
        ("push_d.prom", GOOD.replace("\n", "\r\n")),  # CRLF from a Windows pipe
        ("push_e.prom", "# HELP node_textfile_mtime_seconds h\nnode_textfile_mtime_seconds 1\n"),
        ("push_f.prom", "app_box 2\n"),  # another file's family
    ],
)
def test_put_refuses_before_writing(tmp_path: Path, name: str, text: str) -> None:
    box = tmp_path / "box.prom"
    box.write_text("# TYPE app_box gauge\napp_box 1\n")
    got = _put(tmp_path, name, text, _judge(tmp_path))
    assert got.rc == 1 and got.message.startswith("refused"), got.message
    assert sorted(p.name for p in tmp_path.iterdir()) == ["box.prom"]
    assert box.read_text() == "# TYPE app_box gauge\napp_box 1\n"


def test_put_rolls_back_what_the_exporter_does_not_serve(tmp_path: Path) -> None:
    assert _put(tmp_path, "push_g.prom", "push_g 1\n", _serves()).rc == 1
    assert not (tmp_path / "push_g.prom").exists()  # a new file is removed
    # read but NOT exposed: the exporter serves go_* itself and drops a textfile's copy
    got = _put(
        tmp_path, "push_i.prom", 'go_goroutines{x="1"} 5\n', lambda u: _serves("push_i.prom")(u) + "go_goroutines 9\n"
    )
    assert got.rc == 1 and "not exposed" in got.message
    assert _put(tmp_path, "push_a.prom", GOOD, _judge(tmp_path)).rc == 0
    assert _put(tmp_path, "push_a.prom", "push_x 9\n", _serves()).rc == 1
    assert (tmp_path / "push_a.prom").read_text() == GOOD  # an unserved rewrite restores


def test_put_with_a_silent_exporter_is_written_but_unproven(tmp_path: Path) -> None:
    def down(_u: str) -> str:
        raise OSError("connection refused")

    got = _put(tmp_path, "push_h.prom", "push_h 1\n", down)
    assert got.rc == 3 and "did not answer" in got.message
    assert (tmp_path / "push_h.prom").exists()


def test_put_passes_unrelated_neighbours_and_fails_closed_on_an_unreadable_one(tmp_path: Path) -> None:
    (tmp_path / "other.prom").write_text("# TYPE app_other gauge\napp_other 1\n")  # no shared family
    got = _put(tmp_path, "push_a.prom", GOOD, _judge(tmp_path))
    assert got.rc == 0, got.message
    (tmp_path / "dir.prom").mkdir()  # listed but unreadable: the check could not look, so no pass
    got = _put(tmp_path, "push_b.prom", GOOD.replace("push_x", "push_y"), _judge(tmp_path))
    assert got.rc == 2 and "could not check" in got.message, got.message
    assert not (tmp_path / "push_b.prom").exists()
    assert _put(tmp_path / "missing", "push_a.prom", GOOD, _judge(tmp_path)).rc == 2


# A writer's new version renamed its file but left the old one behind: the same family, a different
# HELP, the same series. The collector reports "inconsistent metric help text" and sets
# node_textfile_scrape_error for EVERY file in the directory until someone removes one of them.
OLD_RUN = '# HELP job_rc rc of the last copy phase (0 ok)\n# TYPE job_rc gauge\njob_rc{phase="seed"} 0\n'
NEW_RUN = '# HELP job_rc copy phase: rc of the last run\n# TYPE job_rc gauge\njob_rc{phase="seed"} 0\n'


def test_write_refuses_a_family_another_file_declares_differently(tmp_path: Path) -> None:
    (tmp_path / "job_seed.prom").write_text(OLD_RUN)
    with pytest.raises(ValueError, match=r"HELP for job_rc differs from job_seed\.prom") as e:
        tf.write(tmp_path, "job.prom", NEW_RUN)
    assert "1 series also in job_seed.prom" in str(e.value)
    assert not (tmp_path / "job.prom").exists()  # refused: nothing written
    retyped = NEW_RUN.replace("copy phase: rc of the last run", "rc of the last copy phase (0 ok)")
    with pytest.raises(ValueError, match=r"TYPE for job_rc is counter here, gauge in job_seed\.prom"):
        tf.write(tmp_path, "job.prom", retyped.replace("gauge", "counter").replace('"seed"', '"top"'))
    with pytest.raises(ValueError, match="HELP for job_rc differs"):  # a missing HELP is its own value
        tf.write(tmp_path, "job.prom", 'job_rc{phase="top"} 0\n')
    tf.write(tmp_path, "job.prom", NEW_RUN, check=False)  # the caller may still opt out


def test_write_passes_a_rewrite_and_a_consistent_family_split(tmp_path: Path) -> None:
    tf.write(tmp_path, "job.prom", NEW_RUN)
    tf.write(tmp_path, "job.prom", NEW_RUN.replace("} 0", "} 2"))  # the same file, rewritten
    split = NEW_RUN.replace('"seed"', '"top"')  # same HELP and TYPE, its own series
    tf.write(tmp_path, "job_top.prom", split)
    tf.write(tmp_path, "unrelated.prom", "app_other 1\n")
    assert sorted(q.name for q in tmp_path.iterdir()) == ["job.prom", "job_top.prom", "unrelated.prom"]


def test_write_fails_closed_when_the_directory_cannot_be_listed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        tf.write(tmp_path / "missing", "job.prom", NEW_RUN)
    (tmp_path / "dir.prom").mkdir()  # IsADirectoryError on POSIX, PermissionError on Windows
    with pytest.raises((IsADirectoryError, PermissionError)):
        tf.write(tmp_path, "job.prom", NEW_RUN)
    assert not (tmp_path / "job.prom").exists()


def test_default_fetch_reads_the_exporter_over_http(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def read(self) -> bytes:
            return b"app_a 1\n\xff"

    seen: list[tuple[str, float]] = []

    def urlopen(url: str, timeout: float) -> _Resp:
        seen.append((url, timeout))
        return _Resp()

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert tf._fetch("http://exporter.invalid/metrics") == "app_a 1\n\ufffd"
    assert seen == [("http://exporter.invalid/metrics", 5)]


def test_a_sibling_removed_mid_scan_is_skipped_not_raised(tmp_path: Path) -> None:
    (tmp_path / "a.prom").write_text(OLD_RUN)
    (tmp_path / "b.prom").write_text(OLD_RUN)
    scan = tf._others(tmp_path, "x.prom")
    assert next(scan)[0] == "a.prom"  # the listing is taken; b.prom goes before its read
    (tmp_path / "b.prom").unlink()
    assert list(scan) == []


def test_put_refuses_a_sibling_that_appears_after_its_clash_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "push_old.prom").write_text(GOOD.replace("# HELP push_x x", "# HELP push_x other"))
    monkeypatch.setattr(tf, "_clash", lambda *_a: None)  # the sibling lands between scan and write
    got = _put(tmp_path, "push_a.prom", GOOD, _judge(tmp_path))
    assert got.rc == 1 and "HELP for push_x differs" in got.message, got.message
    assert not (tmp_path / "push_a.prom").exists()


def test_a_split_family_changes_its_help_with_peers_and_deadlocks_without(tmp_path: Path) -> None:
    v1 = '# HELP job_up up v1\n# TYPE job_up gauge\njob_up{i="%s"} 1\n'
    tf.write(tmp_path, "job_a.prom", v1 % "a")
    tf.write(tmp_path, "job_b.prom", v1 % "b")
    v2 = v1.replace("up v1", "up v2")
    with pytest.raises(ValueError, match=r"HELP for job_up differs from job_b\.prom"):
        tf.write(tmp_path, "job_a.prom", v2 % "a")  # undeclared: each writer refused against the other
    tf.write(tmp_path, "job_a.prom", v2 % "a", peers=["job_*.prom"])  # declared: a peer may lag
    tf.write(tmp_path, "job_b.prom", v2 % "b", peers=["job_*.prom"])
    tf.write(tmp_path, "job_b.prom", v2 % "b")  # converged: strict passes again
    with pytest.raises(ValueError, match=r"1 series also in job_a\.prom"):  # peers never excuse a series
        tf.write(tmp_path, "job_b.prom", v1 % "a", peers=["job_*.prom"])


@pytest.mark.parametrize(
    ("why", "mine", "theirs"),
    [
        ("an empty HELP is no HELP", '# HELP m \nm{s="a"} 1\n', 'm{s="b"} 1\n'),
        ("HELP is unescaped", '# HELP m say \\"hi\\"\nm{s="a"} 1\n', '# HELP m say "hi"\nm{s="b"} 1\n'),
        ("a declared family with no samples is dropped", "# HELP m one\n# TYPE m gauge\nn 1\n", "# HELP m two\nm 1\n"),
        (
            "_total does not fold",
            '# HELP req a\n# TYPE req counter\nreq_total{s="a"} 1\n',
            '# HELP req b\n# TYPE req counter\nreq_total{s="b"} 1\n',
        ),
        (
            "an uppercase TYPE in a sibling is still gauge",
            '# TYPE m gauge\nm{s="a"} 1\n',
            '# TYPE m GAUGE\nm{s="b"} 1\n',
        ),
        ("a gauge does not fold its _count", "# TYPE foo gauge\nfoo 1\n", 'foo_count{x="1"} 3\n'),
    ],
)
def test_write_passes_what_the_collector_merges_cleanly(tmp_path: Path, why: str, mine: str, theirs: str) -> None:
    (tmp_path / "theirs.prom").write_text(theirs)
    tf.write(tmp_path, "mine.prom", mine)


@pytest.mark.parametrize(
    ("why", "mine", "theirs", "match"),
    [
        ("trailing blanks are HELP text", '# HELP m desc \nm{s="a"} 1\n', '# HELP m desc\nm{s="b"} 1\n', "HELP for m"),
        (
            "a counter named like an untyped _total",
            '# TYPE req counter\nreq_total{a="1"} 1\n',
            '# TYPE req_total counter\nreq_total{a="2"} 1\n',
            "TYPE for req_total is untyped here, counter",
        ),
        (
            "a sibling malformed() rejects still merges",
            '# TYPE x counter\nx{i="a"} 1\n',
            '# HELP x h\n# TYPE x GAUGE\nx{i="a"} 1\n',
            "TYPE for x is counter here, gauge",
        ),
        (
            "a gauge on a summary's suffix",
            "# TYPE foo summary\nfoo_count 1\nfoo_sum 2\n",
            'foo_count{x="1"} 3\n',
            "foo_count is a summary/histogram suffix",
        ),
        (
            "a summary over a gauge's name",
            'foo_count{x="1"} 3\n',
            "# TYPE foo summary\nfoo_count 1\nfoo_sum 2\n",
            "foo_count is a summary/histogram suffix",
        ),
    ],
)
def test_write_refuses_what_the_collector_drops(tmp_path: Path, why: str, mine: str, theirs: str, match: str) -> None:
    (tmp_path / "theirs.prom").write_text(theirs)
    with pytest.raises(ValueError, match=match):
        tf.write(tmp_path, "mine.prom", mine)


def test_a_dangling_symlink_sibling_fails_closed(tmp_path: Path) -> None:
    try:
        (tmp_path / "gone.prom").symlink_to(tmp_path / "nowhere.prom")
    except OSError:
        pytest.skip("symlinks need privilege here")
    with pytest.raises(FileNotFoundError):
        tf.write(tmp_path, "job.prom", NEW_RUN)


def test_peers_never_excuse_a_suffix_claim_and_refuse_a_bare_string(tmp_path: Path) -> None:
    (tmp_path / "job_b.prom").write_text("# TYPE foo summary\nfoo_count 1\nfoo_sum 2\n")
    with pytest.raises(ValueError, match="foo_count is a summary/histogram suffix"):
        tf.write(tmp_path, "job_a.prom", 'foo_count{x="1"} 3\n', peers=["job_*.prom"])
    with pytest.raises(TypeError, match="not one string"):
        tf.write(tmp_path, "job_a.prom", '# TYPE x gauge\nx{i="a"} 1\n', peers="job_*.prom")
