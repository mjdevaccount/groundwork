"""The cross-request page cache and its key (canonical URL, TTL, poison bound)."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from content_data.research.domain.text import canonical_url
from content_data.research.repositories.fetch_cache_repo import FetchCacheRepo


def test_tracking_params_are_stripped():
    assert canonical_url("https://x.com/a?utm_source=news&utm_campaign=q3&id=7") == canonical_url(
        "https://x.com/a?id=7"
    )


def test_fragment_is_dropped_and_host_lowercased():
    assert canonical_url("https://X.COM/a#section-2") == "https://x.com/a"


def test_param_order_does_not_matter():
    assert canonical_url("https://x.com/a?b=2&a=1") == canonical_url("https://x.com/a?a=1&b=2")


def test_the_PATH_is_left_alone():
    """A miss is cheap, a wrong page is not: trailing slash and path case can be load-bearing."""
    assert canonical_url("https://x.com/a/") != canonical_url("https://x.com/a")
    assert canonical_url("https://x.com/A") != canonical_url("https://x.com/a")


def test_a_meaningful_query_param_survives():
    assert "id=7" in canonical_url("https://x.com/a?id=7&fbclid=zz")


def test_garbage_in_does_not_raise():
    assert isinstance(canonical_url("not a url"), str)


@pytest.fixture
def fc(tmp_path):
    return FetchCacheRepo(str(tmp_path / "fc.db"))


def test_round_trip(fc):
    body = "hello world " * 60
    fc.put("https://x.com/a", body)
    assert fc.get("https://x.com/a") == body


def test_a_tracking_param_still_hits(fc):
    body = "article body " * 50
    fc.put("https://x.com/a?id=1", body)
    assert fc.get("https://x.com/a?id=1&utm_source=news") == body


def test_expired_entries_are_not_served(fc):
    fc.put("https://x.com/a", "stale " * 100)
    with closing(sqlite3.connect(fc.path)) as c, c:
        c.execute("UPDATE fetch_cache SET ts = ts - ?", (fc.ttl_s + 60,))
    assert fc.get("https://x.com/a") is None


def test_a_miss_is_None_not_an_exception(fc):
    assert fc.get("https://never.fetched/x") is None


def test_a_broken_cache_degrades_to_fetching(tmp_path):
    broken = FetchCacheRepo(str(tmp_path))  # a directory: open cannot succeed
    assert broken.get("https://x.com/a") is None
    assert broken.put("https://x.com/a", "body " * 200) is None


def test_rows_are_bounded(tmp_path):
    fc = FetchCacheRepo(str(tmp_path / "fc.db"), max_rows=5)
    for i in range(12):
        fc.put(f"https://x.com/{i}", "b" * 600)
    with closing(sqlite3.connect(fc.path)) as c, c:
        assert c.execute("SELECT count(*) FROM fetch_cache").fetchone()[0] <= 5


def test_the_content_hash_identifies_syndication(fc):
    assert fc.put("https://a.com/x", "same story " * 60) == fc.put("https://b.com/y", "same story " * 60)


def test_tiny_bodies_are_refused(fc):
    """A bot wall that answers 200 must not be re-served for an hour."""
    assert fc.put("https://x.com/a", "Enable JavaScript to continue") is None
    assert fc.get("https://x.com/a") is None


def test_real_bodies_still_cache(fc):
    body = "word " * 200
    assert fc.put("https://x.com/a", body) is not None
    assert fc.get("https://x.com/a") == body
