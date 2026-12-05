"""host-kit ships some platform-kit modules as vendored FILES: each must be that module byte for byte.

A host runs a system `python3` with no packages, so host-kit carries a copy of a stdlib-only
platform-kit module under `host_kit/files/`. Two copies of one text drift unless something compares
them; this test is that comparison, and it reads both by path (host-kit imports no first-party code).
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


def test_the_twin_table_names_real_files() -> None:
    assert TWINS, "no twins declared: this test would pass while comparing nothing"
    for name, source in TWINS.items():
        assert (HOST_FILES / name).is_file(), name
        assert source.is_file(), source


@pytest.mark.parametrize("name", sorted(TWINS))
def test_each_vendored_module_is_its_platform_kit_source_byte_for_byte(name: str) -> None:
    got, want = (HOST_FILES / name).read_bytes(), TWINS[name].read_bytes()
    assert got == want, f"host-kit files/{name} differs from {TWINS[name].relative_to(ROOT)}: copy the module over"


def test_the_comparison_fires_on_a_one_byte_difference(tmp_path: pathlib.Path) -> None:
    src = next(iter(TWINS.values())).read_bytes()
    (tmp_path / "x.py").write_bytes(src + b"#")
    assert (tmp_path / "x.py").read_bytes() != src
