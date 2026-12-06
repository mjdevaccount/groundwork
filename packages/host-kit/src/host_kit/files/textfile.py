"""node_exporter textfile metrics: one writer, one strict checker, and a write proven served. Stdlib only.

A probe on a timer publishes by dropping a `*.prom` file into the directory node_exporter's textfile
collector reads. Every hand-rolled writer has to learn the same rules, each from a failure nobody saw:

  ATOMIC   a sibling temp file (never `*.prom`) and `os.replace`, so a scrape never reads half a file.
  0644     node_exporter runs unprivileged; a 0600 file (what `tempfile.mkstemp` makes) is never read,
           and the series silently never appears.
  LF ONLY  a CR anywhere makes the type `gauge\\r`, and the collector drops the WHOLE file.
  STRICT   one bad line drops the whole file too, reported only in `node_textfile_scrape_error`.
           `malformed` names each shape the collector was seen rejecting, so a writer refuses first.
  MERGED   the collector merges a family across every `*.prom` in the directory. Two explicit
           HELP texts that differ log "inconsistent metric help text", drop the later file's family
           and set `node_textfile_scrape_error`; a TYPE that differs, an explicit HELP against none,
           a series two files carry, or a name a summary/histogram's suffix claims is dropped at
           gather SILENTLY (a log line, no error gauge). `write` reads its siblings first and
           refuses; a directory it cannot read is an OSError, never a silent pass.
  SERVED   reading a file is not exposing it: a family the exporter serves itself (`go_*`,
           `process_*`) is read and dropped. `put` asks the exporter after the write and rolls back
           a file that does not come out.

    parse(text, names=, prefix=)    [(name, {label: value}, float)]; a non-float value is NaN, never 0
    malformed(text)                 ["line N: why"] for every line the collector drops the file for
    families(text)                  the metric family names a file declares or samples
    escape_label(value)             a value safe inside `label="..."` (backslash, quote, newline)
    write(directory, name, text, peers=)   atomic, 0644, LF; refuses a bad name, malformed text or a
                                    family another file in the directory declares differently (ValueError)
    put(directory, name, text, exporter_url=, prefix=)   write, then prove it served -> Put(rc, message)

`put` exit codes, for a CLI that wraps it: 0 written and served, 1 refused (nothing changed), 2 the
directory or a sibling file could not be read or written (fail closed, nothing proven), 3 written but
the exporter did not answer (unproven). A pusher that stops pushing leaves its file in place, so
`node_textfile_mtime_seconds` is the age a staleness rule reads.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import urllib.request
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

__all__ = ["Put", "escape_label", "families", "malformed", "parse", "put", "write"]

_SAMPLE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+\S+)?$")
_STRICT = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)$")
_META = re.compile(r"^#\s*(HELP|TYPE)\s+([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\s+(.*))?$")
_LABEL = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"\s*,?')
_UNESCAPE = {"\\\\": "\\", '\\"': '"', "\\n": "\n"}
_TYPES = frozenset({"counter", "gauge", "histogram", "summary", "untyped"})
#: The sample suffixes the parser folds into a family, by that family's TYPE (prometheus/common expfmt).
#: Nothing else folds: `req_total` under `# TYPE req counter` is a family of its own, `req_total`.
_FOLDS = {
    "summary": ("_sum", "_count"),
    "histogram": ("_sum", "_count", "_bucket"),
    "gaugehistogram": ("_sum", "_count", "_bucket"),
}

#: The family prefix the exporter's own collectors own; a textfile that declares one corrupts them.
EXPORTER_OWNED = "node_"


def escape_label(value: object) -> str:
    """`value` as text safe inside `label="..."`, per the exposition format."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _unescape(text: str) -> str:
    return re.sub(r"\\[\\\"n]", lambda e: _UNESCAPE[e.group(0)], text)


def _labels(body: str) -> dict[str, str] | None:
    out: dict[str, str] = {}
    pos = 0
    while pos < len(body):
        m = _LABEL.match(body, pos)
        if not m:
            return None if body[pos:].strip() else out
        out[m.group(1)] = _unescape(m.group(2))
        pos = m.end()
    return out


def parse(
    text: str, names: Iterable[str] | None = None, prefix: str | None = None
) -> list[tuple[str, dict[str, str], float]]:
    """Every sample as (name, labels, value). The LENIENT reader: comments, HELP/TYPE and malformed
    lines are skipped, never raised on; a value that is not a float parses to NaN (blind, never 0).
    `names` keeps only those metric names, `prefix` only names starting with it."""
    keep = set(names) if names is not None else None
    out: list[tuple[str, dict[str, str], float]] = []
    for raw in text.splitlines():
        ln = raw.strip()
        m = _SAMPLE.match(ln) if ln and not ln.startswith("#") else None
        if not m:
            continue
        name, body, val = m.groups()
        if (keep is not None and name not in keep) or (prefix is not None and not name.startswith(prefix)):
            continue
        lab = _labels(body or "")
        if lab is None:
            continue
        try:
            f = float(val)
        except ValueError:
            f = math.nan
        out.append((name, lab, f))
    return out


def _family(name: str, typed: dict[str, str]) -> str:
    for suf in ("_bucket", "_count", "_sum"):
        if name.endswith(suf) and suf in _FOLDS.get(typed.get(name[: -len(suf)], "").lower(), ()):
            return name[: -len(suf)]
    return name


@dataclass
class _Seen:
    """What `malformed` has read so far in one file."""

    typed: dict[str, str] = field(default_factory=dict)
    helped: set[str] = field(default_factory=set)
    sampled: set[str] = field(default_factory=set)
    series: set[tuple[object, ...]] = field(default_factory=set)


def _meta_error(kind: str, name: str, rest: str, seen: _Seen) -> str | None:
    if kind == "HELP":
        dup = name in seen.helped
        seen.helped.add(name)
        if dup:
            return f"second HELP line for {name}"
        # expfmt reads a HELP backslash as `\\`, `\n` or `\"` only; anything else (a trailing one
        # included) is "invalid escape sequence" and the collector drops the whole file
        return f"invalid escape in the HELP for {name}" if "\\" in re.sub(r'\\[\\n"]', "", rest) else None
    err = None
    if name in seen.typed:
        err = f"second TYPE line for {name}"
    elif name in seen.sampled:
        err = f"TYPE for {name} after its samples"
    elif rest not in _TYPES:
        err = f"unknown metric type {rest!r}"
    seen.typed.setdefault(name, rest)
    return err


def _sample_error(ln: str, seen: _Seen) -> str | None:
    m = _STRICT.match(ln)
    if not m:
        loose = _SAMPLE.match(ln)
        if loose and _labels(loose.group(2) or "") is not None:
            return "client-side timestamp (node_exporter skips the whole file)"
        return "not a sample"
    name, body, val = m.groups()
    lab = _labels(body or "")
    if lab is None:
        return "malformed label set"
    try:
        float(val)
        bad_value = "_" in val  # Python reads 1_000; Go's ParseFloat does not
    except ValueError:
        bad_value = True
    if bad_value:
        return f"value {val!r} is not a float"
    seen.sampled.add(_family(name, seen.typed))
    key = (name, tuple(sorted(lab.items())))
    if key in seen.series:
        return f"duplicate series {name}" + (f"{{{body}}}" if body else "")
    seen.series.add(key)
    return None


def malformed(text: str) -> list[str]:
    """Every line node_exporter's textfile collector drops the FILE for, as `line N: why`.

    Each rule is a shape the collector was seen rejecting: a carriage return, a client-side
    timestamp, a second or late TYPE/HELP, an unknown type, a value Go's ParseFloat refuses
    (`1_000`), a duplicate series. Not exhaustive, which is why `put` also asks the exporter."""
    out: list[str] = []
    seen = _Seen()
    for n, raw in enumerate(text.split("\n"), 1):
        ln = raw.strip()
        if "\r" in raw:
            err: str | None = "carriage return (CRLF text; the collector reads the type as 'gauge\\r')"
        elif not ln:
            continue
        elif ln.startswith("#"):
            m = _META.match(ln)
            if not m:
                continue  # a plain comment
            err = _meta_error(m.group(1), m.group(2), (m.group(3) or "").strip(), seen)
        else:
            err = _sample_error(ln, seen)
        if err:
            out.append(f"line {n}: {err}")
    return out


def families(text: str) -> set[str]:
    """The metric family names a file declares (HELP/TYPE) or samples."""
    out: set[str] = set()
    for raw in text.splitlines():
        ln = raw.strip()
        meta = ln.startswith("#")
        m = _META.match(ln) if meta else _SAMPLE.match(ln)
        if m:
            out.add(m.group(2) if meta else m.group(1))
    return out


@dataclass(frozen=True)
class _Shape:
    """What the collector merges one file's families by: HELP, TYPE and series."""

    helps: dict[str, str]
    types: dict[str, str]
    series: frozenset[tuple[str, tuple[tuple[str, str], ...]]]
    names: frozenset[str]


def _shape(text: str) -> _Shape:
    """As expfmt reads it: HELP keeps trailing blanks, is unescaped, and an empty one is no HELP at all;
    a TYPE is case-blind."""
    helps: dict[str, str] = {}
    types: dict[str, str] = {}
    for raw in text.split("\n"):
        if (m := _META.match(raw.lstrip())) is None:
            continue
        if m.group(1) == "TYPE":
            types.setdefault(m.group(2), (m.group(3) or "").strip().lower())
        elif m.group(3):
            helps.setdefault(m.group(2), _unescape(m.group(3)))
    samples = parse(text)
    return _Shape(
        helps,
        types,
        frozenset((n, tuple(sorted(lab.items()))) for n, lab, _v in samples),
        frozenset(_family(n, types) for n, _lab, _v in samples),  # expfmt drops a family with no samples
    )


def _others(directory: Path, name: str) -> Iterator[tuple[str, str]]:
    """(name, text) of every OTHER `*.prom` in `directory`, as the collector lists them. Fails CLOSED:
    a directory or file that cannot be read raises OSError, because a check that could not look must
    not pass. Only a file removed between the listing and the read is skipped."""
    with os.scandir(directory) as it:
        names = sorted(e.name for e in it if e.name.endswith(".prom") and e.name != name)
    for other in names:
        try:
            yield other, (directory / other).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            if (directory / other).is_symlink():  # dangling: the collector's open fails on it too
                raise


def _claimed(shape: _Shape) -> set[str]:
    """The names a summary/histogram family claims for its suffixes (client_golang refuses another)."""
    return {fam + suf for fam in shape.names for suf in _FOLDS.get(shape.types.get(fam, ""), ())}


def _conflicts(directory: Path, name: str, text: str, peers: Iterable[str] = ()) -> list[str]:
    """Every way `text` as `name` breaks the collector's merge with the other files in `directory`.

    A missing HELP counts as its own value: the collector gives that file the default "Metric read
    from ..." text, which then disagrees with the other file's explicit one. EVERY sibling is
    compared, even one `malformed` rejects: that checker is stricter than the collector, which still
    merges an uppercase TYPE or a duplicate series, so skipping it would be a false pass. A sibling
    matching a `peers` glob may lag a HELP/TYPE change (a rollout); its series and suffix claims
    still count."""
    if isinstance(peers, str):  # a bare string iterates as characters, and "*" matches every file
        raise TypeError("peers is a list of glob patterns, not one string")
    globs = tuple(peers)
    mine = _shape(text)
    out: list[str] = []
    for other, body in _others(directory, name):
        theirs = _shape(body)
        lagging = any(fnmatchcase(other, g) for g in globs)
        for fam in sorted(set() if lagging else mine.names & theirs.names):
            if mine.helps.get(fam) != theirs.helps.get(fam):
                out.append(f"HELP for {fam} differs from {other}")
            if (t := mine.types.get(fam, "untyped")) != (o := theirs.types.get(fam, "untyped")):
                out.append(f"TYPE for {fam} is {t} here, {o} in {other}")
        if dup := sorted(mine.series & theirs.series):
            out.append(f"{len(dup)} series also in {other}, e.g. {dup[0][0]}")
        if claim := sorted((_claimed(mine) & theirs.names) | (_claimed(theirs) & mine.names)):
            out.append(f"{claim[0]} is a summary/histogram suffix claimed across {name} and {other}")
    return out


def _check_name(name: str) -> None:
    if "/" in name or "\\" in name or not name.endswith(".prom") or name.startswith("."):
        raise ValueError(f"a textfile is a bare *.prom file name, got {name!r}")


def write(
    directory: str | os.PathLike[str], name: str, text: str, *, check: bool = True, peers: Iterable[str] = ()
) -> Path:
    """Write `text` as `<directory>/<name>`: atomic, world-readable, LF only. Returns the path.

    ValueError (nothing written) for a name that is not a bare `*.prom`, or, with `check`, for text
    `malformed` rejects or that disagrees with another `*.prom` in `directory` on a family's HELP or
    TYPE, repeats one of its series, or takes a name its summary/histogram suffixes claim: the
    collector would drop the family, so the previous file stays in place and its age shows the
    writer is stuck. With `check`, a directory or sibling file that cannot be read is an OSError
    (fail closed).

    A family split across files (one per instance) whose HELP or TYPE changes needs `peers`: glob
    patterns of the sibling files that carry it. Without them, every writer is refused against the
    others' old text and none can move first; with them, a peer may lag the change."""
    _check_name(name)
    body = text if text.endswith("\n") else text + "\n"
    if check and (bad := malformed(body)):
        raise ValueError(f"{name} is not valid exposition text: {'; '.join(bad[:3])}")
    path = Path(directory) / name
    if check and (clash := _conflicts(path.parent, name, body, peers)):
        raise ValueError(f"{name} would break the collector's merge: {'; '.join(clash[:3])}")
    tmp = path.with_name(f".{name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:  # never newline-translated
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


@dataclass(frozen=True)
class Put:
    """A `put` verdict: rc 0 served, 1 refused (nothing changed), 2 could not look, 3 written but unproven."""

    rc: int
    message: str


def _fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as r:
        raw: bytes = r.read()
    return raw.decode("utf-8", "replace")


def _clash(directory: Path, name: str, mine: set[str]) -> str | None:
    """A family of `mine` that another file in the directory already declares (OSError if unreadable)."""
    for other, body in _others(directory, name):
        if clash := mine & families(body):
            return f"{name} re-declares {sorted(clash)[:3]} from {other}"
    return None


def _refusal(directory: Path, name: str, text: str, prefix: str) -> str | None:
    try:
        _check_name(name)
    except ValueError as e:
        return str(e)
    why = None
    if not name.startswith(prefix):
        why = f"{name} does not start {prefix!r}, so it could clobber another producer's file"
    elif not text.strip():
        why = f"empty body for {name} (a pusher with nothing to say must not blank a file)"
    elif bad := malformed(text):
        why = f"{name} is not valid exposition text ({'; '.join(bad[:3])})"
    elif owned := sorted(f for f in families(text) if f.startswith(EXPORTER_OWNED)):
        why = f"{name} declares exporter-owned families {owned[:3]}"
    return why or _clash(directory, name, families(text))


def put(
    directory: str | os.PathLike[str],
    name: str,
    text: str,
    *,
    exporter_url: str,
    prefix: str,
    fetch: Callable[[str], str] = _fetch,
) -> Put:
    """Write `text` as `name`, then ask the exporter at `exporter_url` whether it serves it.

    Refused (rc 1, nothing written) when the name is not a bare `*.prom` starting `prefix` (so one
    pusher never clobbers another producer's file), the body is empty or malformed, it declares an
    exporter-owned family, or it re-declares a family another file in the directory declares. After
    the write the exporter must expose this file's `node_textfile_mtime_seconds` AND every pushed
    series; if not, the previous file is restored (or the new one removed) and the put is refused.
    An exporter that does not answer is rc 3: written, unproven. A directory or sibling file that
    cannot be read or written is rc 2 (fail closed: the check could not look, so nothing passes). A
    served put's message carries the sha256 of the text, the receipt a remote pusher checks."""
    d = Path(directory)
    path = d / name
    try:
        if why := _refusal(d, name, text, prefix):
            return Put(1, f"refused: {why}")
        before = path.read_bytes() if path.exists() else None
        write(d, name, text)
    except ValueError as e:  # a sibling that appeared after the clash scan
        return Put(1, f"refused: {e}")
    except OSError as e:
        return Put(2, f"could not check or write {path} ({type(e).__name__}: {e}); nothing proven")
    try:
        body = fetch(exporter_url)
    except Exception as e:
        return Put(3, f"wrote {path} but the exporter at {exporter_url} did not answer ({type(e).__name__}: {e})")
    exposed = parse(body)
    served = any(
        n == "node_textfile_mtime_seconds" and lab.get("file", "").rsplit("/", 1)[-1] == name for n, lab, _v in exposed
    )
    have = {(n, tuple(sorted(lab.items()))) for n, lab, _v in exposed}
    missing = [n for n, lab, _v in parse(text) if (n, tuple(sorted(lab.items()))) not in have]
    if served and not missing:
        return Put(0, f"wrote {path} sha256={hashlib.sha256(text.encode('utf-8')).hexdigest()} served")
    if before is None:
        path.unlink(missing_ok=True)
    else:
        write(d, name, before.decode("utf-8", "replace"), check=False)
    why = f"{len(missing)} series not exposed, e.g. {missing[0]}" if missing else "file not read"
    return Put(1, f"refused: the exporter did not serve {name} after the write ({why}; rolled back)")
