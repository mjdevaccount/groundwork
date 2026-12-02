"""The spool contract: what the writers put on disk is what the reference reader reads back."""

from __future__ import annotations

import datetime as dt
import os
from typing import TYPE_CHECKING

import pytest

from platform_kit.notify import policy as pol
from platform_kit.notify import spool

from .files import POLICY

if TYPE_CHECKING:
    from pathlib import Path

UTC_NOON = dt.datetime(2026, 6, 15, 12, 0, 5, tzinfo=dt.UTC)


def test_header_safe_transliterates_then_drops() -> None:
    assert spool.header_safe(f"A {chr(0x00B7)} B {chr(0x2014)} C{chr(0x2026)}") == "A - B - C..."
    assert spool.header_safe(f"x{chr(0x4E2D)}y") == "xy"


def test_header_safe_never_returns_empty() -> None:
    assert spool.header_safe(chr(0x4E2D)) == "notice"
    assert spool.header_safe("  ", fallback="unlabelled") == "unlabelled"


@pytest.mark.parametrize("topic", [None, "alerts"])
def test_write_then_read_round_trips(tmp_path: Path, topic: str | None) -> None:
    push = spool.SpooledPush(
        title=f"line one\nline {chr(0x2014)} two",
        priority="4",
        tags="warning,box",
        fired="09:15",
        body="first\nsecond\n",
        topic=topic,
    )
    d = tmp_path / "spool"
    assert spool.write_msg(d, push)
    (f,) = d.glob("*.msg")
    assert not list(d.glob(".*.tmp"))  # the temp name was renamed away
    back = spool.read_msg(f, with_topic=topic is not None)
    assert back == spool.SpooledPush("line one line - two", "4", "warning,box", "09:15", "first\nsecond\n", topic)


def test_header_count_is_the_format() -> None:
    four = spool.render_msg(spool.SpooledPush("t", "3", "", "07:00", "b"))
    five = spool.render_msg(spool.SpooledPush("t", "3", "", "07:00", "b", topic="x"))
    assert four.split("\n") == ["t", "3", "", "07:00", "b"]
    assert five.split("\n") == ["t", "3", "", "07:00", "x", "b"]
    assert spool.DEFERRED_HEADERS == 4 and spool.UNDELIVERED_HEADERS == 5


def test_read_refuses_a_short_file(tmp_path: Path) -> None:
    f = tmp_path / "1.msg"
    f.write_text("t\n3\n", encoding="utf-8")
    with pytest.raises(ValueError, match="needs 5 header lines"):
        spool.read_msg(f, with_topic=True)


def test_read_with_no_body(tmp_path: Path) -> None:
    f = tmp_path / "1.msg"
    f.write_text("t\n3\n\n07:00", encoding="utf-8")
    assert spool.read_msg(f, with_topic=False).body == ""


def test_write_msg_is_false_when_the_dir_cannot_be_made(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    assert spool.write_msg(blocker / "sub", spool.SpooledPush("t", "3", "", "07:00", "b")) is False


def test_append_digest_keeps_the_first_line_cut(tmp_path: Path) -> None:
    f = tmp_path / "digest" / "lines"
    assert spool.append_digest(f, fired="08:00", title="T", body="x" * 200 + "\nsecond")
    assert spool.append_digest(f, fired="08:01", title="U", body="")
    assert f.read_text(encoding="utf-8").splitlines() == [
        f"08:00 T{spool.DIGEST_SEP}{'x' * 160}",
        f"08:01 U{spool.DIGEST_SEP}",
    ]
    assert " " + chr(0x2014) + " " == spool.DIGEST_SEP


def test_append_digest_is_false_on_oserror(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    assert spool.append_digest(blocker / "a" / "lines", fired="08:00", title="T", body="b") is False


def test_ledger_add_and_count(tmp_path: Path) -> None:
    p = pol.load(POLICY)
    assert spool.ledger_count(tmp_path, p, "svc", UTC_NOON) == 0
    assert spool.ledger_add(tmp_path, p, "svc", "4", UTC_NOON)
    assert spool.ledger_add(tmp_path, p, "svc", "3", UTC_NOON)
    assert spool.ledger_count(tmp_path, p, "svc", UTC_NOON) == 2
    f = tmp_path / p.ledger_rel("svc", UTC_NOON)
    assert f.read_text(encoding="utf-8").splitlines() == ["12:00:05 4", "12:00:05 3"]
    assert p.sent_today(tmp_path, UTC_NOON) == {"svc": 2}  # the policy's reader agrees


def test_ledger_count_is_none_when_blind(tmp_path: Path) -> None:
    p = pol.load(POLICY)
    f = tmp_path / p.ledger_rel("svc", UTC_NOON)
    f.mkdir(parents=True)  # a directory where the file should be: exists, unreadable as a file
    assert spool.ledger_count(tmp_path, p, "svc", UTC_NOON) is None


def test_ledger_add_is_false_on_oserror(tmp_path: Path) -> None:
    p = pol.load(POLICY)
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    assert spool.ledger_add(blocker, p, "svc", "4", UTC_NOON) is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_ledger_day_dir_is_world_writable(tmp_path: Path) -> None:
    p = pol.load(POLICY)
    assert spool.ledger_add(tmp_path, p, "svc", "4", UTC_NOON)
    mode = (tmp_path / p.ledger_rel("svc", UTC_NOON)).parent.stat().st_mode & 0o7777
    assert mode == 0o1777
