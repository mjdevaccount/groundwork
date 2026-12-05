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
    ],
)
def test_malformed_fires_on_every_shape_the_collector_drops(why: str, body: str) -> None:
    assert any(why in g for g in tf.malformed(body)), tf.malformed(body)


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


def test_put_skips_unreadable_and_unrelated_neighbours(tmp_path: Path) -> None:
    (tmp_path / "dir.prom").mkdir()  # globbed but unreadable: skipped, never a refusal
    (tmp_path / "other.prom").write_text("# TYPE app_other gauge\napp_other 1\n")  # no shared family
    got = _put(tmp_path, "push_a.prom", GOOD, _judge(tmp_path))
    assert got.rc == 0, got.message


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
