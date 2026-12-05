"""The pin rules, ported case for case from the release/build/CUDA check this package replaces."""

from __future__ import annotations

import pytest

from serve_profiles import rules
from serve_profiles.schema import Pins
from serve_profiles.upstream import UpstreamError

from ._fakes import FakeUpstream, asset, consistent_upstream, data, profile

ASSETS = [
    "llama-b12359-bin-win-cuda-13.5-x64.zip",
    "cudart-llama-bin-win-cuda-13.5-x64.zip",
    "llama-b12359-bin-win-cuda-12.4-x64.zip",
]


def pins(**kw: str | None) -> Pins:
    base: dict[str, str | None] = {
        "llama_cpp_release": "v1.0.0",
        "llama_cpp_build": "b12359",
        "cuda": "13.5",
        "llama_cpp_skip": "v1.1.0",
        "llama_swap": "v277",
    }
    return Pins.model_validate(base | kw)


def test_the_bundled_profile_is_clean_offline() -> None:
    assert rules.validate(profile()) == []


@pytest.mark.parametrize(
    ("release", "skip", "want"),
    [
        ("v1.0.0", "v1.1.0", ""),  # skip above the release
        ("v1.0.0", None, ""),  # no skip
        ("v1.2.0", "v1.1.0", "the skip is stale"),
        ("v1.1.0", "v1.0.0", "the skip is stale"),
        ("v1.9.0", "v1.10.0", ""),  # compared as versions, not strings
    ],
)
def test_the_skip_rule(release: str, skip: str | None, want: str) -> None:
    got = rules.skip_findings(pins(llama_cpp_release=release, llama_cpp_skip=skip))
    assert (want in " ".join(got)) if want else got == []


def test_taking_the_skip_is_one_message_that_names_no_build() -> None:
    got = rules.skip_findings(pins(llama_cpp_release="v1.1.0", llama_cpp_skip="v1.1.0"))
    assert len(got) == 1 and "close this change" in got[0]
    assert "llama_cpp_build=b" not in got[0]


def test_a_consistent_pin_set_is_clean() -> None:
    assert (
        rules.pin_set_findings(pins(), "win-x64", prerelease=False, nightly_tag="b12359\n", build_assets=ASSETS) == []
    )


def test_a_release_moved_alone_is_red_and_names_the_build() -> None:
    got = rules.pin_set_findings(
        pins(llama_cpp_release="v1.1.0"), "win-x64", prerelease=False, nightly_tag="b12774", build_assets=ASSETS
    )
    assert got == ["llama_cpp_release=v1.1.0 ships b12774, but llama_cpp_build=b12359 - set llama_cpp_build=b12774"]


def test_a_prerelease_and_an_unreadable_tag_are_findings() -> None:
    got = rules.pin_set_findings(pins(), "win-x64", prerelease=True, nightly_tag="", build_assets=ASSETS)
    assert any("PRERELEASE" in g for g in got)
    assert any("names no b-build (nightly-tag.txt read '')" in g for g in got)


def test_an_unbuilt_cuda_names_the_offer() -> None:
    got = rules.pin_set_findings(
        pins(cuda="13.4"), "win-x64", prerelease=False, nightly_tag="b12359", build_assets=ASSETS
    )
    assert got and got[0].endswith("win-x64 CUDA on offer: 12.4, 13.5")
    none = rules.pin_set_findings(pins(cuda="13.4"), "win-x64", prerelease=False, nightly_tag="b12359", build_assets=[])
    assert none[0].endswith("on offer: none")


def test_a_missing_runtime_archive_is_red() -> None:
    got = rules.pin_set_findings(
        pins(),
        "win-x64",
        prerelease=False,
        nightly_tag="b12359",
        build_assets=["llama-b12359-bin-win-cuda-13.5-x64.zip"],
    )
    assert got and "has no cudart-llama-bin-win-cuda-13.5-x64.zip" in got[0]


def test_the_ubuntu_asset_names() -> None:
    assert rules.cuda_assets("ubuntu-x64", "b1", "13.5") == (
        "llama-b1-bin-ubuntu-cuda-13.5-x64.tar.gz",
        "cudart-llama-b1-bin-ubuntu-cuda-13.5-x64.tar.gz",
    )
    got = rules.pin_set_findings(
        pins(cuda="13.4"),
        "ubuntu-x64",
        prerelease=False,
        nightly_tag="b12359",
        build_assets=["llama-b12359-bin-ubuntu-cuda-12.8-x64.tar.gz"],
    )
    assert got[0].endswith("ubuntu-x64 CUDA on offer: 12.8")


def test_check_pins_against_a_consistent_upstream() -> None:
    assert rules.check_pins(profile(), consistent_upstream()) == []


def test_check_stops_at_a_taken_skip_without_reading_upstream() -> None:
    d = data()
    d["pins"] |= {
        "llama_cpp_release": "v1.1.0",
        "llama_cpp_build": "b12774",
        "llama_cpp_skip": "v1.1.0",
    }  # also known_bad
    up = consistent_upstream()
    got = rules.check(profile(d), up)
    assert len(got) == 1 and "close this change" in got[0]
    assert up.asked == []


def test_check_reports_each_finding_once() -> None:
    d = data()
    d["pins"]["llama_cpp_skip"] = "v0.9.0"  # stale: at or below the release
    d["known_bad"][1]["versions"].append("v0.9.0")
    got = rules.check(profile(d), consistent_upstream())
    assert got == ["llama_cpp_skip=v0.9.0 is at or below llama_cpp_release=v1.1.1 - the skip is stale; delete it"]
    assert rules.check(profile(), consistent_upstream()) == []


def test_check_pins_a_release_upstream_does_not_have() -> None:
    d = data()
    d["pins"]["llama_cpp_release"] = "v0.9.9"
    got = rules.check_pins(profile(d), consistent_upstream())
    assert got == ["llama_cpp_release=v0.9.9 is not a release of ggml-org/llama.cpp"]


def test_check_pins_a_release_with_no_tag_asset_and_a_build_with_no_release() -> None:
    up = consistent_upstream()
    up.add("ggml-org/llama.cpp", "v1.1.1")  # no nightly-tag.txt
    assert any("names no b-build" in g for g in rules.check_pins(profile(), up))
    up = consistent_upstream()
    del up.releases[("ggml-org/llama.cpp", "b12977")]
    assert any("has no llama-b12977-bin-win-cuda-13.5-x64.zip" in g for g in rules.check_pins(profile(), up))


def test_check_pins_the_llama_swap_pin() -> None:
    up = consistent_upstream()
    del up.releases[("mostlygeek/llama-swap", "v278")]
    assert rules.check_pins(profile(), up) == ["llama_swap=v278 is not a release of mostlygeek/llama-swap"]
    up.add("mostlygeek/llama-swap", "v278", asset("x"), prerelease=True)
    assert rules.check_pins(profile(), up) == ["llama_swap=v278 is a PRERELEASE upstream"]


def test_check_pins_could_not_look() -> None:
    with pytest.raises(UpstreamError):
        rules.check_pins(profile(), FakeUpstream(fail=True))


def test_known_bad_fires_on_a_refused_pin_or_flag() -> None:
    d = data()
    d["pins"]["cuda"] = "13.2"
    assert any("cuda=13.2 is known bad (cuda-13.2)" in g for g in rules.validate(profile(d)))
    d = data()
    d["pins"] |= {"llama_cpp_release": "v1.1.0", "llama_cpp_build": "b12774", "llama_cpp_skip": None}
    del d["pins"]["llama_cpp_skip"]
    assert any("known bad (llama-cpp-v1.1.0-mtp)" in g for g in rules.validate(profile(d)))
    d = data()
    d["models"][0]["flags"].append("--cache-reuse 256")  # the 9B has an mmproj
    assert any("model qwen3.5-9b carries --cache-reuse" in g for g in rules.validate(profile(d)))
    d = data()
    d["known_bad"][2]["with_mmproj"] = False  # unconditional: the 27B (no mmproj) is caught too
    assert any("model qwen3.6-27b carries --cache-reuse" in g for g in rules.validate(profile(d)))


def test_a_skip_needs_a_reason() -> None:
    d = data()
    d["known_bad"] = [r for r in d["known_bad"] if r["kind"] != "llama_cpp"]
    d["pins"]["llama_cpp_skip"] = "v1.2.0"  # above the release, with no row saying why
    assert rules.validate(profile(d)) == [
        "llama_cpp_skip=v1.2.0 has no llama_cpp known_bad row saying why it is skipped"
    ]


def test_the_bundled_tuple_is_unproven() -> None:
    verdict = rules.proof(profile())
    assert verdict.status == "unproven" and verdict.rows == ()


def test_a_row_on_the_exact_tuple_proves_it_and_a_partial_one_does_not() -> None:
    d = data()
    d["evidence"][0]["measured_on"] = {"llama_cpp_build": "b12977", "cuda": "13.5", "llama_swap": "v278"}
    verdict = rules.proof(profile(d))
    assert verdict.status == "proven" and [e.id for e in verdict.rows] == ["spec-draft-n-max"]
    d["evidence"][0]["measured_on"] = {"llama_cpp_build": "b12977", "llama_swap": "v278"}  # CUDA not recorded
    assert rules.proof(profile(d)).status == "unproven"
