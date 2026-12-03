"""The migration tree on disk: which files are migrations, in what order, and how high it goes.

A migration is a file whose NAME matches `pattern` with the version in group 1 and the slug in
group 2. The default, `NNN_slug.sql` (three digits, a lower-case slug), is the rule a migrator
applies by; anything else in the directory (a README, a snapshot, a baseline) is not a migration,
and a file the migrator would never run is not one either. Order is NUMERIC: `99` after `105` as a
string, before it as a version.
"""

from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass

from platform_kit.stamp import doc_sha

#: `NNN_slug.sql`: group 1 the version, group 2 the slug.
NAME_PATTERN: re.Pattern[str] = re.compile(r"^(\d{3})_([a-z][a-z0-9_]*)\.sql$")


@dataclass(frozen=True)
class MigrationFile:
    version: int
    slug: str
    path: pathlib.Path


def discover(directory: pathlib.Path, *, pattern: re.Pattern[str] = NAME_PATTERN) -> list[MigrationFile]:
    """Every migration in `directory`, in version order. Empty when the directory holds none."""
    out = [MigrationFile(int(m.group(1)), m.group(2), p) for p in directory.iterdir() if (m := pattern.match(p.name))]
    return sorted(out, key=lambda f: (f.version, f.path.name))


def bundled_max(directory: pathlib.Path, *, pattern: re.Pattern[str] = NAME_PATTERN) -> int:
    """The highest version the tree carries; 0 when it carries none (a count, not an unknown)."""
    return max((f.version for f in discover(directory, pattern=pattern)), default=0)


def file_for(version: int, directory: pathlib.Path, *, pattern: re.Pattern[str] = NAME_PATTERN) -> pathlib.Path | None:
    """The file carrying `version`, or None."""
    return next((f.path for f in discover(directory, pattern=pattern) if f.version == version), None)


def file_sha256(path: pathlib.Path) -> str:
    """sha256 hex over the file's BYTES, no newline normalisation: what a migrator records."""
    return doc_sha(path, n=64)
