"""domain/lanes.py -- any category or engine the running SearXNG has; anything else refused, never
silently replaced by the general lane (measured 2026-10-30: categories=nosuchcat returned 29
general results)."""

from __future__ import annotations

import unittest

from content_data.research.domain import lanes

REG = (
    frozenset({"general", "news", "it", "science", "social media", "q&a"}),
    frozenset({"bing", "hackernews", "brave.news", "google cse", "lemmy posts"}),
)


class TestResolve(unittest.TestCase):
    def test_builtin_lane_needs_no_registry(self):
        for cat in (None, "general", "news", "it", "science"):
            assert lanes.resolve(cat, None, None) == (cat, None, None)

    def test_registry_category_is_accepted(self):
        assert lanes.resolve("social media", None, REG) == ("social media", None, None)

    def test_unknown_category_is_refused_with_the_valid_list(self):
        cat, _eng, err = lanes.resolve("nosuchcat", None, REG)
        assert cat is None
        assert "unknown category 'nosuchcat'" in err
        assert "social media" in err  # the caller learns what IS there

    def test_engines_are_exact_names_and_may_be_given_as_a_comma_string(self):
        got = lanes.resolve(None, "hackernews, brave.news,hackernews", REG)
        assert got == (None, ["hackernews", "brave.news"], None)

    def test_unknown_engine_is_refused_not_dropped(self):
        # "brave news" (space) is the 2026-07-30 typo that matched nothing for hours.
        _, eng, err = lanes.resolve(None, ["bing", "brave news"], REG)
        assert eng is None
        assert "'brave news'" in err
        assert "'bing'" not in err

    def test_no_registry_refuses_only_what_needs_it(self):
        assert lanes.resolve("news", None, None)[2] is None
        assert "could not be read" in lanes.resolve("social media", None, None)[2]
        assert "could not be read" in lanes.resolve(None, ["bing"], None)[2]

    def test_a_parked_engine_is_refused_with_its_reason(self):
        # SearXNG runs a disabled engine when named, so a parked one must be refused here or the
        # caller gets an empty 200. Registry or not, alone or in a list; the caller's reason.
        parked = {"forum": "parked: refuses unauthenticated readers", "forum search": "parked: same"}
        for reg in (REG, None):
            for asked in (["forum"], ["hackernews", "forum search"], "forum,forum search"):
                _cat, eng, err = lanes.resolve(None, asked, reg, parked)
                assert eng is None, asked
                assert "parked:" in (err or ""), asked

    def test_nothing_is_parked_unless_the_caller_says_so(self):
        reg = (REG[0], REG[1] | {"forum"})
        assert lanes.resolve(None, ["forum"], reg) == (None, ["forum"], None)

    def test_a_normal_engine_list_is_not_touched_by_parking(self):
        parked = {"forum": "parked"}
        assert lanes.resolve(None, ["hackernews", "bing"], REG, parked) == (None, ["hackernews", "bing"], None)
        assert lanes.resolve("social media", None, REG, parked) == ("social media", None, None)

    def test_engine_cap(self):
        many = [f"e{i}" for i in range(lanes.MAX_ENGINES + 1)]
        assert "at most" in lanes.resolve(None, many, REG)[2]

    def test_non_string_category_is_refused(self):
        assert "string" in lanes.resolve(["news"], None, REG)[2]

    def test_blank_category_means_default(self):
        assert lanes.resolve("  ", None, None) == (None, None, None)


class TestParseConfig(unittest.TestCase):
    def test_engine_declared_categories_are_unioned_in(self):
        cats, names = lanes.parse_config(
            {
                "categories": ["general"],
                "engines": [{"name": "x", "categories": ["oddcat"]}, {"name": "y"}, {"categories": ["z"]}],
            }
        )
        assert cats == frozenset({"general", "oddcat", "z"})
        assert names == frozenset({"x", "y"})
