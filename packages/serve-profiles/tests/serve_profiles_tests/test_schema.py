from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any

import pytest

from serve_profiles import schema
from serve_profiles.schema import Flag, ProfileError

from ._fakes import bundled_text, data, profile

if TYPE_CHECKING:
    from pathlib import Path


def test_the_bundled_profile_loads() -> None:
    p = schema.loads(bundled_text())
    assert p.name == "16gb-blackwell"
    assert p.pins.llama_cpp_build == "b12977"
    assert [m.id for m in p.models][:2] == ["qwen3.5-9b", "qwen3.6-27b"]
    chat = p.model("qwen3.5-9b")
    assert chat is not None and chat.mmproj is not None and chat.mmproj.remote_file == "mmproj-BF16.gguf"
    assert chat.gguf.remote_file == "Qwen3.5-9B-Q6_K.gguf"
    assert p.model("nope") is None
    assert p.evidence[0].date == dt.date(2026, 7, 30)
    assert p.evidence[2].measured_on.cuda is None  # not recorded: unknown, never a guess


def test_load_reads_a_file(tmp_path: Path) -> None:
    f = tmp_path / "p.toml"
    f.write_text(bundled_text(), encoding="utf-8")
    assert schema.load(f).name == "16gb-blackwell"


@pytest.mark.parametrize(
    ("text", "flag"),
    [
        ("--ctx-size 65536", Flag(name="--ctx-size", value="65536")),
        ("--kv-unified", Flag(name="--kv-unified")),
        ("-ngl 99", Flag(name="-ngl", value="99")),
    ],
)
def test_a_flag_parses(text: str, flag: Flag) -> None:
    assert Flag.parse(text) == flag
    assert flag.text() == text


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("", "single-spaced"),
        ("--a b c", "single-spaced"),
        ("--a  b", "single-spaced"),
        ("ctx-size 1", "not a llama-server option name"),
        ("--Ctx 1", "not a llama-server option name"),
        ("--port 8080", "set by the renderer"),
        ("--log-file x.log", "set by the renderer"),
        ("--alias a", "set by the renderer"),
        ("--chat-template-kwargs #x", "'#'"),  # the folded-scalar trap: a '#' value never renders
        ("--x a;b", "'#' or ';'"),
    ],
)
def test_a_bad_flag_is_refused(text: str, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        Flag.parse(text)


def _bad(mutate: Any, match: str) -> None:
    d = data()
    mutate(d)
    with pytest.raises(ValueError, match=match):
        profile(d)


def test_flags_must_be_unique_per_model() -> None:
    _bad(lambda d: d["models"][0]["flags"].append("--ctx-size 4096"), "flags repeated")


def test_a_flag_object_is_accepted_as_is() -> None:
    d = data()
    d["models"][0]["flags"] = [Flag(name="--jinja")]
    assert profile(d).models[0].flags == (Flag(name="--jinja"),)


def test_a_flags_value_that_is_not_a_list_is_refused() -> None:
    _bad(lambda d: d["models"][0].__setitem__("flags", "--jinja"), "flags")


def test_artifacts_are_checked() -> None:
    _bad(lambda d: d["models"][0]["gguf"].__setitem__("sha256", "abc"), "64 hex")
    _bad(lambda d: d["models"][0]["gguf"].__setitem__("file", "dir/x.gguf"), "bare .gguf")
    _bad(lambda d: d["models"][0]["gguf"].__setitem__("file", "x.bin"), "bare .gguf")
    _bad(lambda d: d["models"][0]["gguf"].__setitem__("sha256", 7), "string")
    d = data()
    d["models"][0]["gguf"]["sha256"] = d["models"][0]["gguf"]["sha256"].upper()
    assert profile(d).models[0].gguf.sha256.islower()


def test_ids_and_aliases_are_checked() -> None:
    _bad(lambda d: d["models"][0].__setitem__("id", "Qwen"), "model id")
    _bad(lambda d: d.__setitem__("name", "Big Box"), "profile name")
    _bad(lambda d: d["models"][0].__setitem__("aliases", ["a,b"]), "alias")
    _bad(lambda d: d["models"][1].__setitem__("aliases", ["qwen3.5"]), "unique")
    _bad(lambda d: d["models"][1].__setitem__("id", "qwen3.5-9b"), "unique")


def test_references_must_resolve() -> None:
    _bad(lambda d: d["evidence"][0].__setitem__("models", ["ghost"]), "unknown models")
    _bad(lambda d: d["swap"]["matrix"]["vars"].__setitem__("x", "ghost"), "unknown models")
    _bad(lambda d: d["smoke"].__setitem__("target", "embeddings"), "not a chat model")
    _bad(lambda d: d["smoke"].__setitem__("target", "ghost"), "not a chat model")
    _bad(lambda d: d["known_bad"].append(dict(d["known_bad"][0])), "known_bad ids")
    _bad(lambda d: d["evidence"].append(dict(d["evidence"][0])), "evidence ids")


def test_known_bad_rows_have_their_shape() -> None:
    _bad(lambda d: d["known_bad"][0].__setitem__("versions", []), "lists the versions")
    _bad(lambda d: d["known_bad"][2].pop("flag"), "only on, a flag row")
    _bad(lambda d: d["known_bad"][0].__setitem__("flag", "--x"), "only on, a flag row")
    _bad(lambda d: d["known_bad"][3].__setitem__("with_mmproj", True), "flag row only")
    _bad(lambda d: d["known_bad"][1].__setitem__("upstream", "http://x"), "https")


def test_tables_are_rectangular() -> None:
    _bad(lambda d: d["evidence"][0]["table"]["rows"].append(["only one"]), "cells for")


def test_the_smoke_model_is_pinned_to_a_revision() -> None:
    _bad(lambda d: d["smoke"]["gguf"].pop("revision"), "pin the repository revision")
    _bad(lambda d: d["smoke"]["mmproj"].__setitem__("revision", "main"), "pin the repository revision")
    d = data()
    d["smoke"].pop("mmproj")
    assert profile(d).smoke.mmproj is None


def test_pins_are_strict() -> None:
    _bad(lambda d: d["pins"].__setitem__("llama_cpp_release", "v1.0.0 # pinned"), "pattern")
    _bad(lambda d: d["pins"].__setitem__("llama_cpp_build", "12359"), "pattern")
    _bad(lambda d: d["pins"].__setitem__("llama_cpp_skip", "b12774"), "pattern")
    _bad(lambda d: d.__setitem__("surprise", 1), "Extra inputs")


def test_loads_turns_every_failure_into_a_profile_error() -> None:
    with pytest.raises(ProfileError, match="not TOML"):
        schema.loads("a = = 1")
    with pytest.raises(ProfileError, match="not TOML"):
        schema.loads("a = 1\na = 2\n")  # a key written twice is an error, never a silent first-wins
    with pytest.raises(ProfileError, match="profile_format"):
        schema.loads("name = 'x'\n")
