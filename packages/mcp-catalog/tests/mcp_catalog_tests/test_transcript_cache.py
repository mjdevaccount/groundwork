"""The shared transcript walk and per-file cache: what is trusted, what is dropped, what is written."""

from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING

import pytest

from mcp_catalog.transcript_cache import FORMAT, FileCache, due_files

if TYPE_CHECKING:
    import pathlib


def touch(root: pathlib.Path, name: str, body: str = "x\n", age_days: float = 0.0) -> pathlib.Path:
    """A transcript file whose mtime is `age_days` old."""
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))
    return path


class TestDueFiles:
    def test_newest_first_and_only_the_window(self, tmp_path: pathlib.Path) -> None:
        touch(tmp_path, "old.jsonl", age_days=40)
        touch(tmp_path, "p/mid.jsonl", age_days=2)
        touch(tmp_path, "new.jsonl")
        touch(tmp_path, "notes.txt")
        got = [p.name for p, _ in due_files(tmp_path, time.time() - 30 * 86400)]
        assert got == ["new.jsonl", "mid.jsonl"]


class TestFileCache:
    def test_no_path_caches_nothing_and_writes_nothing(self, tmp_path: pathlib.Path) -> None:
        f = touch(tmp_path, "a.jsonl")
        c = FileCache(None, 1)
        c.put(f, f.stat(), [1])
        c.save()
        assert (c.note, c.get(f, f.stat()), sorted(p.name for p in tmp_path.iterdir())) == ("none", None, ["a.jsonl"])

    def test_a_round_trip_hits_until_the_file_changes(self, tmp_path: pathlib.Path) -> None:
        f, path = touch(tmp_path, "a.jsonl"), tmp_path / "c" / "cache.json"
        first = FileCache(path, 2)
        first.put(f, f.stat(), ["e"])
        first.save()
        assert first.note == "new"
        again = FileCache(path, 2)
        assert (again.note, again.get(f, f.stat())) == (None, ["e"])
        touch(tmp_path, "a.jsonl", "x\ny\n")
        assert FileCache(path, 2).get(f, f.stat()) is None

    def test_save_keeps_only_the_entries_used(self, tmp_path: pathlib.Path) -> None:
        a, b, path = touch(tmp_path, "a.jsonl"), touch(tmp_path, "b.jsonl"), tmp_path / "cache.json"
        c = FileCache(path, 1)
        c.put(a, a.stat(), 1)
        c.put(b, b.stat(), 2)
        c.save()
        d = FileCache(path, 1)
        assert d.get(a, a.stat()) == 1
        d.save()
        assert list(json.loads(path.read_text(encoding="utf-8"))["files"]) == [str(a)]

    @pytest.mark.parametrize(
        ("body", "note"),
        [
            ("{nope", "reset (JSONDecodeError)"),
            ('{"version": 0, "files": {}}', "reset (another version)"),
            ('{"version": 1, "format": "' + FORMAT + '", "files": []}', "reset (another version)"),
            ('{"version": 1, "format": "plain", "files": {}}', "reset (another version)"),
            ("[1]", "reset (another version)"),
        ],
    )
    def test_a_bad_cache_is_reset_never_trusted(self, tmp_path: pathlib.Path, body: str, note: str) -> None:
        path = tmp_path / "cache.json"
        path.write_text(body, encoding="utf-8")
        assert FileCache(path, 1).note == note

    @pytest.mark.parametrize("blob", ["not base64!", "aGVsbG8=", 7, None])
    def test_an_entry_that_does_not_decode_is_a_miss(self, tmp_path: pathlib.Path, blob: object) -> None:
        f, path = touch(tmp_path, "a.jsonl"), tmp_path / "cache.json"
        st = f.stat()
        entry = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "z": blob}
        path.write_text(json.dumps({"version": 1, "format": FORMAT, "files": {str(f): entry}}), encoding="utf-8")
        c = FileCache(path, 1)
        assert (c.note, c.get(f, st)) == (None, None)
        c.save()
        assert json.loads(path.read_text(encoding="utf-8"))["files"] == {}

    def test_an_unreadable_cache_is_reset(self, tmp_path: pathlib.Path) -> None:
        assert FileCache(tmp_path, 1).note in {"reset (IsADirectoryError)", "reset (PermissionError)"}

    def test_a_write_that_fails_leaves_no_temp_file(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(src: str, dst: object) -> None:
            raise PermissionError(dst)

        monkeypatch.setattr("mcp_catalog.transcript_cache.os.replace", refuse)
        c = FileCache(tmp_path / "c" / "cache.json", 1)
        c.save()
        assert (c.note, list((tmp_path / "c").iterdir())) == ("save failed (PermissionError)", [])

    def test_a_non_os_error_still_raises_and_leaves_no_temp_file(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_a: object, **_k: object) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr("mcp_catalog.transcript_cache.json.dump", boom)
        with pytest.raises(KeyboardInterrupt):
            FileCache(tmp_path / "c" / "cache.json", 1).save()
        assert list((tmp_path / "c").iterdir()) == []
