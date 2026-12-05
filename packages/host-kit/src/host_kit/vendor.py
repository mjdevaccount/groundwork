"""Vendored files: kit text RENDERED into a consumer's tree and held there byte-equal.

A host runs bash, POSIX awk and a system ``python3`` with no package manager, so the files under
``host_kit/files/`` are not imported from an installed kit: they are COPIED beside the scripts that
source or import them. A copy that is edited in place, or left behind when the kit moves, is the
failure this module exists to catch: ``check`` holds every declared copy byte-equal to what
``render`` makes of the kit's file, and the consumer's CI runs it at the pinned kit version.

A consumer's instance values never enter the kit. Each file declares the TOKENS it may be rendered
with (an identifier such as ``HOST_KIT_ENV_FILE``); the consumer's config maps each to its own
identifier, and ``render`` replaces the token wherever it stands as a whole word. The config::

    pin = "0.1.0"                 # the host-kit version these copies were rendered by

    [[vendor]]
    dest = "scripts"              # a directory, relative to the config's root
    files = ["lib_env.py", "lib-env.sh"]
    tokens = { HOST_KIT_ENV_FILE = "APP_ENV_FILE" }

``check`` refuses to answer (``VendorError``) when the running kit is not ``pin``: a copy compared
with another version's text would report drift that is only a version skew, or hide drift behind it.
"""

from __future__ import annotations

import dataclasses
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path

FILES_DIR = Path(__file__).with_name("files")

#: The tokens each shipped file may be rendered with. A file is shipped only with an entry here.
TOKENS: Mapping[str, frozenset[str]] = {
    "lib_env.py": frozenset({"HOST_KIT_ENV_FILE"}),
    "lib-env.sh": frozenset({"HOST_KIT_ENV_FILE"}),
    # platform-kit's `textfile`, stdlib only, for a host python3 with no packages; byte-equal to it
    # (the workspace's tests/test_host_kit_twins.py), so there is ONE text and two ways to ship it.
    "textfile.py": frozenset(),
}

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DEST = re.compile(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*")


class VendorError(ValueError):
    """The config cannot be acted on: unreadable, malformed, or naming what the kit does not ship."""


@dataclasses.dataclass(frozen=True)
class Entry:
    """One ``[[vendor]]`` table: these kit files, rendered with these tokens, under ``dest``."""

    dest: str
    files: tuple[str, ...]
    tokens: Mapping[str, str]


@dataclasses.dataclass(frozen=True)
class Config:
    """A consumer's vendoring config: the pinned kit version and every entry."""

    pin: str
    entries: tuple[Entry, ...]


def shipped() -> tuple[str, ...]:
    """Every file the kit ships for vendoring, sorted by name."""
    return tuple(sorted(p.name for p in FILES_DIR.iterdir() if p.is_file() and not p.name.startswith(".")))


def render(name: str, tokens: Mapping[str, str]) -> bytes:
    """The kit's ``name`` with each token replaced, as a whole word, by its consumer value.

    Raises:
        VendorError: ``name`` is not shipped, a token is not one ``name`` declares, or a value is
            not an identifier.
    """
    allowed = TOKENS.get(name)
    if allowed is None or not (FILES_DIR / name).is_file():
        raise VendorError(f"host-kit ships no file named {name!r}")
    unknown = sorted(set(tokens) - allowed)
    if unknown:
        raise VendorError(f"{name}: no token {unknown[0]!r} (it declares {sorted(allowed)})")
    text = (FILES_DIR / name).read_bytes().decode("utf-8")
    for token, value in sorted(tokens.items()):
        if not _IDENT.fullmatch(value):
            raise VendorError(f"{name}: the value for {token} is not an identifier")
    if not tokens:
        return text.encode("utf-8")
    # ONE pass over every token: a value that spells another token's name is never replaced twice
    words = "|".join(re.escape(t) for t in sorted(tokens, key=len, reverse=True))
    pattern = re.compile(rf"(?<![A-Za-z0-9_])(?:{words})(?![A-Za-z0-9_])")
    return pattern.sub(lambda m: tokens[m.group(0)], text).encode("utf-8")


def _entry(raw: object, i: int) -> Entry:
    if not isinstance(raw, dict):
        raise VendorError(f"vendor[{i}] is not a table")
    dest, files, tokens = raw.get("dest"), raw.get("files"), raw.get("tokens", {})
    extra = sorted(set(raw) - {"dest", "files", "tokens"})
    if extra:
        raise VendorError(f"vendor[{i}]: unknown key {extra[0]!r}")
    if not isinstance(dest, str) or not _DEST.fullmatch(dest) or {".", ".."} & set(dest.split("/")):
        raise VendorError(f"vendor[{i}].dest must be a relative directory inside the root, no `.` or `..`")
    if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
        raise VendorError(f"vendor[{i}].files must be a non-empty list of file names")
    if not isinstance(tokens, dict) or not all(isinstance(v, str) for v in tokens.values()):
        raise VendorError(f"vendor[{i}].tokens must map a token to an identifier")
    return Entry(dest=dest, files=tuple(files), tokens=dict(tokens))


def load(path: Path) -> Config:
    """Parse and validate a consumer's config (module docstring).

    Raises:
        VendorError: the file is unreadable, not TOML, or not the shape above.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise VendorError(f"{path.name}: cannot read it ({type(e).__name__})") from e
    pin, vendor = raw.get("pin"), raw.get("vendor")
    if not isinstance(pin, str) or not pin:
        raise VendorError(f"{path.name}: `pin` (the host-kit version) is missing")
    if not isinstance(vendor, list) or not vendor:
        raise VendorError(f"{path.name}: no [[vendor]] table: a config that vendors nothing cannot look")
    entries = tuple(_entry(v, i) for i, v in enumerate(vendor))
    seen: set[str] = set()
    for ent in entries:
        for f in ent.files:
            render(f, ent.tokens)  # an unknown file or token is a config error, before any write
            unmapped = sorted(TOKENS[f] - set(ent.tokens))
            if unmapped:  # a forgotten mapping renders the kit's name and checks clean: refuse it
                raise VendorError(
                    f"{ent.dest}/{f}: no value for token {unmapped[0]!r} (map it to itself to keep the kit's name)"
                )
            where = f"{ent.dest}/{f}"
            if where.casefold() in seen:  # casefold: one file on a case-insensitive disk
                raise VendorError(f"{where} is declared twice")
            seen.add(where.casefold())
    return Config(pin=pin, entries=entries)


def _at_pin(config: Config, version: str) -> None:
    if version != config.pin:
        raise VendorError(f"the config pins host-kit {config.pin}, but {version} is running: install the pin")


def write(root: Path, config: Config, version: str) -> list[Path]:
    """Render every declared copy under ``root``; returns the paths written.

    Raises:
        VendorError: ``version`` (the running kit) is not the config's ``pin``: a render from another
            version would read as drift at the pin.
    """
    _at_pin(config, version)
    out = []
    for e in config.entries:
        (root / e.dest).mkdir(parents=True, exist_ok=True)
        for f in e.files:
            p = root / e.dest / f
            p.write_bytes(render(f, e.tokens))
            out.append(p)
    return out


def check(root: Path, config: Config, version: str) -> list[str]:
    """Every declared copy that is missing or differs from its render, as a sentence; [] = clean.

    Raises:
        VendorError: ``version`` (the running kit) is not the config's ``pin``.
    """
    _at_pin(config, version)
    found = []
    for e in config.entries:
        for f in e.files:
            p = root / e.dest / f
            if not p.is_file():
                found.append(f"{e.dest}/{f} is missing: run `host-kit vendor --write`")
            elif p.read_bytes() != render(f, e.tokens):
                found.append(
                    f"{e.dest}/{f} is not host-kit {version}'s {f}: edit the kit, then `host-kit vendor --write`"
                )
    return found
