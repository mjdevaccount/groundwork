"""platform_kit.io: the size limits (both directions) and the day-rotated JSONL append that never raises."""

from __future__ import annotations

import io as stdio
import json
import logging
import zipfile
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from platform_kit import io


def _zip(name: str, body: bytes) -> zipfile.ZipFile:
    buf = stdio.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, body)
    return zipfile.ZipFile(stdio.BytesIO(buf.getvalue()))


def test_a_size_at_the_limit_passes_and_one_over_is_refused_naming_it() -> None:
    io.check_size(10, limit=10, what="body")
    with pytest.raises(io.TooLargeError, match="body is 11 bytes, over the 10 byte limit"):
        io.check_size(11, limit=10, what="body")


def test_a_member_at_the_limit_is_read_and_one_over_is_refused() -> None:
    assert io.read_member(_zip("a.xml", b"x" * 10), "a.xml", limit=10) == b"x" * 10
    with pytest.raises(io.TooLargeError, match=r"a\.xml"):
        io.read_member(_zip("a.xml", b"x" * 11), "a.xml", limit=10)


def test_a_member_that_inflates_past_its_declared_size_is_stopped() -> None:
    z = _zip("a.xml", b"x" * 1000)
    z.getinfo("a.xml").file_size = 5  # the sender's claim, understated
    with pytest.raises((io.TooLargeError, zipfile.BadZipFile)):
        io.read_member(z, "a.xml", limit=10)


def test_the_default_limits_are_generous_and_ordered() -> None:
    assert io.MAX_DOWNLOAD_BYTES >= 10_000_000
    assert io.MAX_MEMBER_BYTES >= io.MAX_DOWNLOAD_BYTES


class _Log:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def warning(self, msg: str, /, *args: Any) -> None:
        self.calls.append((msg, *args))


def test_appends_one_stamped_line_per_record_in_the_utc_day_file(tmp_path) -> None:
    log = _Log()
    assert io.append_daily(tmp_path / "errs", {"msg": "boom", "n": 1}, log=log, what="error-report")
    assert io.append_daily(tmp_path / "errs", {"msg": "two"}, log=log, what="error-report")
    (f,) = (tmp_path / "errs").glob("*.jsonl")
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
    assert [r["msg"] for r in rows] == ["boom", "two"]
    assert not log.calls
    assert f.stem == rows[0]["received_at"][:10]  # the stamp and the file share one clock read


def test_the_day_is_the_utc_day_even_for_a_zoned_clock(tmp_path) -> None:
    late_east = datetime(2026, 3, 2, 1, 30, tzinfo=timezone(timedelta(hours=5)))  # 2026-03-01 20:30 UTC
    assert io.append_daily(tmp_path, {"a": 1}, now=late_east)
    (f,) = tmp_path.glob("*.jsonl")
    assert f.name == "2026-03-01.jsonl"
    assert json.loads(f.read_text(encoding="utf-8"))["received_at"] == late_east.astimezone(UTC).isoformat()


def test_a_filesystem_error_is_logged_and_reported_never_raised(tmp_path) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x")
    log = _Log()
    assert io.append_daily(blocker, {"a": 1}, log=log, what="web-vital") is False
    assert log.calls[0][:2] == ("%s JSONL write failed: %s", "web-vital")


def test_without_a_logger_the_miss_lands_on_the_module_logger(tmp_path, caplog) -> None:
    blocker = tmp_path / "f"
    blocker.write_text("x")
    with caplog.at_level(logging.WARNING, logger="platform_kit.io"):
        assert io.append_daily(blocker, {"a": 1}) is False
    assert "record JSONL write failed" in caplog.text
