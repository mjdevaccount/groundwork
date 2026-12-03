"""A shrink-only baseline of known findings.

The baseline freezes the drift that existed when a catalog was seeded. It may only SHRINK: a
baselined finding that is gone is itself a finding until its line is deleted (`--prune-baseline`),
`--write-baseline` refuses to add a key, and `--against REF` fails a line added by hand since REF.
Machine state (live client, matcher, plugin, installed, probe and gateway findings) and the
ratchet itself are never baselined: such a line matches nothing, so it reads as stale and fails.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from mcp_catalog.errors import Blind, Finding

if TYPE_CHECKING:
    import pathlib

#: Finding key prefixes a baseline can never hold.
UNBASELINED = ("client-", "matcher-", "plugin-", "baseline-", "installed-", "probe-", "gateway-")
BASELINE_HEADER = (
    "# MCP catalog baseline -- the catalog drift that existed when it was seeded.\n"
    "# SHRINK-ONLY: mcp-catalog check fails on a line here that is no longer found (delete it,\n"
    "# or run --prune-baseline) and --write-baseline refuses to add one. Fix a finding, delete its line.\n"
)


def _keys(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def read_baseline(path: pathlib.Path | None) -> list[str]:
    """The baseline's keys ([] when there is no baseline file)."""
    if path is None or not path.exists():
        return []
    try:
        return _keys(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise Blind(f"cannot read {path}: {exc}") from exc


def write_baseline(path: pathlib.Path, keys: list[str], header: str = BASELINE_HEADER) -> None:
    """The baseline file: the header, then one key per line (LF, UTF-8)."""
    path.write_text(header + "".join(f"{k}\n" for k in keys), encoding="utf-8", newline="\n")


def baseline_growth(root: pathlib.Path, rel: str, ref: str) -> list[Finding]:
    """Keys in the working baseline that `ref`'s copy lacks: a line added by hand.

    `ref` must be a commit in `root`'s history (a shallow clone is `Blind`); no baseline at `ref` is
    a change that seeds it, which is allowed.
    """

    def git(*a: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, timeout=60, check=False)

    try:
        if git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
            raise Blind(f"--against {ref}: no such commit here (a shallow clone? CI needs fetch-depth: 0)")
        shown = git("show", f"{ref}:{rel}")
    except (OSError, subprocess.SubprocessError) as exc:
        raise Blind(f"--against {ref}: git failed: {exc}") from exc
    if shown.returncode != 0:
        return []
    old = set(_keys(shown.stdout))
    return [
        Finding(
            f"baseline-grew {k}",
            f"BASELINE GREW since {ref}: '{k}' was added -- fix the finding, the baseline only shrinks",
        )
        for k in read_baseline(root / rel)
        if k not in old
    ]


def judge(found: list[Finding], baseline: list[str]) -> tuple[list[Finding], list[str], int]:
    """(new findings, stale baseline keys, how many findings the baseline holds)."""
    keys = {f.key for f in found if not f.key.startswith(UNBASELINED)}
    base = set(baseline)
    new = [f for f in found if f.key not in keys or f.key not in base]
    stale = [k for k in baseline if k not in keys]
    return new, stale, len(keys & base)
