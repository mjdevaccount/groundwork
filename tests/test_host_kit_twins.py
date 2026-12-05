"""host-kit ships some platform-kit modules as vendored FILES: each must be that module byte for byte.

A host runs a system `python3` with no packages, so host-kit carries a copy of a stdlib-only
platform-kit module under `host_kit/files/`. Two copies of one text drift unless something compares
them; this test is that comparison, and it reads both by path (host-kit imports no first-party code).
Every `files/*.py` is either a declared twin or declared kit-native, so a new copy cannot slip in
uncompared. The ci.yml `dup-code` job ignores each twin by exact path: this test is its guard.
"""

from __future__ import annotations

import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
HOST_FILES = ROOT / "packages/host-kit/src/host_kit/files"

#: host-kit file name -> the platform-kit module it is a byte copy of.
TWINS = {
    "textfile.py": ROOT / "packages/platform-kit/src/platform_kit/textfile.py",
}

#: host-kit python files that are host-kit's own text (no twin anywhere in the workspace).
NATIVE = frozenset({"lib_env.py"})


def drift(name: str, host_files: pathlib.Path = HOST_FILES, twins: dict[str, pathlib.Path] = TWINS) -> str | None:
    """Why ``name`` is not its twin's bytes, or None when it is."""
    got, want = (host_files / name).read_bytes(), twins[name].read_bytes()
    return None if got == want else f"host-kit files/{name} differs from {twins[name]}: copy the module over"


def test_every_shipped_python_file_is_a_twin_or_native() -> None:
    assert TWINS, "no twins declared: this test would pass while comparing nothing"
    shipped = {p.name for p in HOST_FILES.glob("*.py")}
    assert shipped == set(TWINS) | NATIVE, "declare each files/*.py in TWINS or NATIVE"
    assert not set(TWINS) & NATIVE
    for source in TWINS.values():
        assert source.is_file(), source


@pytest.mark.parametrize("name", sorted(TWINS))
def test_each_vendored_module_is_its_platform_kit_source_byte_for_byte(name: str) -> None:
    assert drift(name) is None, drift(name)


def test_drift_fires_on_a_one_byte_difference(tmp_path: pathlib.Path) -> None:
    name, source = next(iter(TWINS.items()))
    (tmp_path / name).write_bytes(source.read_bytes() + b"#")
    assert drift(name, tmp_path) is not None
    (tmp_path / name).write_bytes(source.read_bytes())
    assert drift(name, tmp_path) is None
