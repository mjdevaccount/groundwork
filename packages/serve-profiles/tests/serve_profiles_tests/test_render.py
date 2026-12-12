"""Both renders against committed golden files, and the render rules one by one.

A change to a golden file is a change to what every consumer runs: regenerate it on purpose with
`serve-profiles render ... --out` and review the diff.
"""

from __future__ import annotations

import configparser
import re
from pathlib import Path

import pytest

from serve_profiles import render
from serve_profiles.render import Host

from ._fakes import data, profile

GOLDEN = Path(__file__).parent / "golden"
HOST = Host(server="/srv/llm/bin/llama-server", models_dir="/srv/llm/models", logs_dir="/srv/llm/logs")


def test_llama_swap_matches_its_golden_file() -> None:
    want = (GOLDEN / "16gb-blackwell.llama-swap.yaml").read_bytes().decode("utf-8")
    assert render.llama_swap(profile(), HOST) == want


def test_presets_match_their_golden_file() -> None:
    want = (GOLDEN / "16gb-blackwell.presets.ini").read_bytes().decode("utf-8")
    assert render.presets(profile(), HOST) == want


def test_no_cmd_block_carries_a_comment_line() -> None:
    """The folded-scalar trap: inside `cmd: >` every line is data."""
    text = render.llama_swap(profile(), HOST)
    for block in re.findall(r"    cmd: >\n((?:      .*\n)+)", text):
        assert all(not line.strip().startswith("#") for line in block.splitlines()), block


def test_the_presets_ini_parses_and_holds_every_flag() -> None:
    """Python's INI reader agrees on the sections and keys (comments `;`, `key = value`)."""
    text = render.presets(profile(), HOST)
    cp = configparser.ConfigParser(interpolation=None, comment_prefixes=(";",), default_section="__none__")
    cp.optionxform = str  # type: ignore[assignment,method-assign]  # keys are case-sensitive upstream
    cp.read_string("[__top__]\n" + text)
    assert cp["__top__"]["version"] == "1"
    assert cp["qwen3.5-9b"]["no-warmup"] == "true"
    assert cp["qwen3.5-9b"]["ngl"] == "99"
    assert cp["qwen3.5-9b"]["alias"] == "qwen3.5"
    assert cp["qwen3.5-9b"]["load-on-startup"] == "true"
    assert "load-on-startup" not in cp["qwen3.6-27b"]
    assert cp["qwen3.5-9b"]["log-file"] == "/srv/llm/logs/qwen3.5-9b.log"


def test_the_shared_section_hoists_only_what_every_model_sets_alike() -> None:
    d = data()
    for m in d["models"]:
        if "--metrics" not in m["flags"]:
            m["flags"].append("--metrics")
    text = render.presets(profile(d), HOST)
    star = text.split("[*]\n", 1)[1].split("\n\n", 1)[0]
    assert star == "metrics = true"
    assert "\nmetrics = true" not in text.split("[*]\n", 1)[1].split("\n\n", 1)[1]


def test_windows_style_host_paths_join_with_a_backslash() -> None:
    host = Host(server="D:\\srv\\llama-server.exe", models_dir="D:\\srv\\models\\", logs_dir="D:\\srv\\logs", port=5800)
    swap = render.llama_swap(profile(), host)
    assert "--model ${models}\\Qwen3.5-9B-MTP-Q6_K.gguf" in swap
    assert "--log-file D:\\srv\\logs\\qwen3.5-9b.log" in swap
    assert "startPort: 5800" in swap
    assert "  models: D:\\srv\\models\\" in swap
    ini = render.presets(profile(), host)
    assert "model = D:\\srv\\models\\Qwen3.5-9B-MTP-Q6_K.gguf" in ini
    assert "; Launch: llama-server --models-preset <this file> --port 5800" in ini


def test_no_logs_dir_writes_no_log_file() -> None:
    host = Host(server="/x/llama-server", models_dir="/m")
    assert "--log-file" not in render.llama_swap(profile(), host)
    assert "log-file" not in render.presets(profile(), host)


def test_the_status_line_says_proven_when_a_row_matches() -> None:
    d = data()
    d["evidence"][0]["measured_on"] = {"llama_cpp_build": "b12977", "cuda": "13.5", "llama_swap": "v280"}
    assert "# Status: PROVEN by spec-draft-n-max." in render.llama_swap(profile(d), HOST)
    assert "# Status: UNPROVEN" in render.llama_swap(profile(), HOST)


def test_optional_sections_are_left_out() -> None:
    d = data()
    d["swap"] = {}
    for m in d["models"]:
        m["residency"] = "on-demand"
    text = render.llama_swap(profile(d), HOST)
    for absent in ("healthCheckTimeout", "logLevel", "matrix:", "hooks:", "startPort"):
        assert absent not in text


@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("qwen3.5", "qwen3.5"),
        ("vendor:20b", "vendor:20b"),
        ("a: b", '"a: b"'),
        ("x:", '"x:"'),
        ("true", '"true"'),
        ("&x", '"&x"'),
        ("C:\\a", "C:\\a"),
    ],
)
def test_yaml_scalars_quote_only_when_needed(value: str, want: str) -> None:
    assert render._scalar(value) == want


def test_bad_host_inputs_are_refused() -> None:
    for kw in (
        {"models_dir": "/a b"},
        {"models_dir": "/m", "server": "/x#y"},
        {"models_dir": "/m", "logs_dir": "a;b"},
        {"models_dir": ""},
        {"models_dir": "/m", "port": 0},
        {"models_dir": "/m", "port": 70000},
    ):
        with pytest.raises(ValueError, match=r"path|port"):
            Host(**kw)


def test_host_aliases_follow_the_profile_s_own() -> None:
    host = Host(server="/x/llama-server", models_dir="/m", aliases={"qwen3.5-9b": ("chat-a", "vendor:20b")})
    swap = render.llama_swap(profile(), host)
    assert "    aliases:\n      - qwen3.5\n      - chat-a\n      - vendor:20b\n" in swap
    assert "alias = qwen3.5,chat-a,vendor:20b\n" in render.presets(profile(), host)


@pytest.mark.parametrize(
    ("aliases", "match"),
    [
        ({"no-such-model": ("a",)}, "models the profile does not have"),
        ({"qwen3.5-9b": ("embeddings",)}, "must be unique"),
        ({"qwen3.5-9b": ("bge-reranker",)}, "must be unique"),
        ({"qwen3.5-9b": ("a,b",)}, "one token"),
        ({"qwen3.5-9b": ("a b",)}, "one token"),
    ],
)
def test_bad_host_aliases_are_refused(aliases: dict[str, tuple[str, ...]], match: str) -> None:
    host = Host(server="/x/llama-server", models_dir="/m", aliases=aliases)
    for target in (render.llama_swap, render.presets):
        with pytest.raises(ValueError, match=match):
            target(profile(), host)


def test_a_line_break_in_free_text_stays_inside_the_comment() -> None:
    """A claim with a newline must not end the comment: the rest would be a YAML key or an INI line."""
    d = data()
    d["evidence"][0]["claim"] = "first line\ntokens: evil\r\n[section]"
    d["hardware"]["arch"] = "blackwell"
    swap, ini = render.llama_swap(profile(d), HOST), render.presets(profile(d), HOST)
    assert "\ntokens: evil" not in swap and "first line tokens: evil [section]" in swap
    assert "\n[section]" not in ini
    for text, mark in ((swap, "#"), (ini, ";")):
        head = text.split("\n\n", 1)[0]
        assert all(line.startswith(mark) for line in head.splitlines()), head


def test_the_swap_target_needs_the_server_binary() -> None:
    with pytest.raises(ValueError, match="server binary"):
        render.llama_swap(profile(), Host(models_dir="/m"))
