"""The profile manifest: one TOML file per hardware class, validated by these frozen models.

A profile is a known-good tuple and its receipts: the pinned llama.cpp and llama-swap builds, the
models (by Hugging Face repository, file and sha256) with the flag set each one runs, the versions
refused and why (`known_bad`), and the measurements behind the choices (`evidence`). Host values
(binary path, model directory, port) are never in it: a renderer takes them as inputs.

Unknown is ``None``, never ``0`` or an empty string: an evidence row whose CUDA version was not
recorded says so, and so cannot prove a tuple.
"""

from __future__ import annotations

import datetime as dt  # noqa: TC003 -- pydantic resolves the `dt.date` field annotation at runtime
import re
import tomllib
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from pathlib import Path

#: Flags that only mean something with a GPU: the CPU smoke drops them, everything else boots as
#: written. Every spelling llama.cpp accepts for each is listed.
GPU_ONLY_FLAGS: frozenset[str] = frozenset(
    {
        "-ngl",
        "--gpu-layers",
        "--n-gpu-layers",
        "-sm",
        "--split-mode",
        "-ts",
        "--tensor-split",
        "-mg",
        "--main-gpu",
    }
)

#: Flags the renderers own (the port, the model and projector paths, the alias list, the log file,
#: the listen address). A profile that sets one would fight the renderer, so the schema refuses it.
RESERVED_FLAGS: frozenset[str] = frozenset(
    {
        "--port",
        "--host",
        "-m",
        "--model",
        "-mm",
        "--mmproj",
        "-a",
        "--alias",
        "--log-file",
    }
)

_FLAG_NAME = re.compile(r"^--?[a-z][a-z0-9-]*$")
#: A flag value is one token both targets can carry: no whitespace, and neither `#` nor `;` (a
#: llama.cpp preset INI ends a value at either; in a YAML folded scalar a `#` line is DATA, so a
#: comment there becomes literal server arguments).
_FLAG_VALUE = re.compile(r"^[^\s#;]+$")
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def check_alias(alias: str) -> str:
    """``alias`` if both targets can carry it (one token: no ',', whitespace, '#' or ';').

    Raises:
        ValueError: it cannot be carried.
    """
    if "," in alias or not _FLAG_VALUE.match(alias):
        raise ValueError(f"alias {alias!r}: one token, no ',', whitespace, '#' or ';'")
    return alias


class _Frozen(BaseModel):
    """The base of every manifest table: immutable, and an unknown key is an error."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="forbid")


class Flag(_Frozen):
    """One llama-server argument: a name and, unless it is a bare switch, one value."""

    name: str
    value: str | None = None

    @classmethod
    def parse(cls, text: str) -> Flag:
        """Read ``"--ctx-size 65536"`` or ``"--kv-unified"``; refuse anything else."""
        parts = text.split()
        if not parts or len(parts) > 2 or text != " ".join(parts):
            raise ValueError(f"flag {text!r}: write a name and at most one value, single-spaced")
        name, value = parts[0], (parts[1] if len(parts) == 2 else None)
        if not _FLAG_NAME.match(name):
            raise ValueError(f"flag {text!r}: {name!r} is not a llama-server option name")
        if name in RESERVED_FLAGS:
            raise ValueError(f"flag {text!r}: {name} is set by the renderer, never by the profile")
        if value is not None and not _FLAG_VALUE.match(value):
            raise ValueError(f"flag {text!r}: a value may not contain whitespace, '#' or ';'")
        return cls(name=name, value=value)

    def argv(self) -> list[str]:
        """The flag as command-line words."""
        return [self.name] if self.value is None else [self.name, self.value]

    def text(self) -> str:
        """The flag as one line, the way the profile writes it."""
        return " ".join(self.argv())


class Artifact(_Frozen):
    """A GGUF file: its name on disk, where it comes from, and its sha256."""

    file: str
    hf_repo: str
    #: The file's name in the repository, when it differs from its name on disk.
    hf_file: str | None = None
    #: A commit of the repository; ``None`` when the source was never pinned to one.
    revision: str | None = None
    sha256: str
    size_gb: float | None = None
    #: True only when the repository's own file was seen to carry this sha256.
    source_verified: bool = False

    @field_validator("sha256", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.lower() if isinstance(v, str) else v

    @field_validator("sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not _SHA256.match(v):
            raise ValueError("sha256 must be 64 hex digits")
        return v

    @field_validator("file", "hf_file")
    @classmethod
    def _file(cls, v: str | None) -> str | None:
        if v is not None and (not v.endswith(".gguf") or "/" in v or "\\" in v or not _FLAG_VALUE.match(v)):
            raise ValueError(f"{v!r}: a bare .gguf file name with no spaces, '#' or ';'")
        return v

    @property
    def remote_file(self) -> str:
        """The file's name in the repository."""
        return self.hf_file or self.file


class Model(_Frozen):
    """One served model: its role, its weights, and the flags it runs with."""

    id: str
    role: Literal["chat", "embed", "rerank"]
    quantization: str
    #: ``resident`` loads at startup and stays; ``on-demand`` loads on the first request.
    residency: Literal["resident", "on-demand"]
    #: Seconds idle before unload; ``0`` never unloads; ``None`` leaves the server's default.
    ttl: int | None = Field(default=None, ge=0)
    aliases: tuple[str, ...] = ()
    #: True when the model writes its own log file (a host's log directory names it).
    log: bool = False
    gguf: Artifact
    mmproj: Artifact | None = None
    flags: tuple[Flag, ...]
    notes: str | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError(f"model id {v!r}: lower-case letters, digits, '.', '_' or '-'")
        return v

    @field_validator("aliases")
    @classmethod
    def _aliases(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for a in v:
            check_alias(a)
        return v

    @field_validator("flags", mode="before")
    @classmethod
    def _parse_flags(cls, v: object) -> object:
        if isinstance(v, (list, tuple)):
            return tuple(Flag.parse(x) if isinstance(x, str) else x for x in v)
        return v

    @field_validator("flags")
    @classmethod
    def _unique_flags(cls, v: tuple[Flag, ...]) -> tuple[Flag, ...]:
        names = [f.name for f in v]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"flags repeated: {dupes}")
        return v

    def flag(self, name: str) -> Flag | None:
        """The model's flag called ``name``, if it carries one."""
        return next((f for f in self.flags if f.name == name), None)


class Hardware(_Frozen):
    """The hardware class the profile was proven on."""

    vram_gb: int = Field(gt=0)
    arch: str
    #: The upstream release asset family the profile runs (`win-x64` or `ubuntu-x64`).
    platform: Literal["win-x64", "ubuntu-x64"]


class Pins(_Frozen):
    """The upstream builds held together. A release tag ships exactly one b-build."""

    llama_cpp_release: str = Field(pattern=r"^v\d+\.\d+\.\d+$")
    llama_cpp_build: str = Field(pattern=r"^b\d+$")
    cuda: str = Field(pattern=r"^\d+\.\d+$")
    #: One stable tag deliberately not taken (a `known_bad` row says why), or ``None``.
    llama_cpp_skip: str | None = Field(default=None, pattern=r"^v\d+\.\d+\.\d+$")
    llama_swap: str = Field(pattern=r"^v\d+$")
    #: The oldest driver known to run the pins; ``None`` when nobody measured one.
    driver_floor: str | None = None
    #: A driver the pins were seen running on; ``None`` when not recorded.
    driver_seen: str | None = None


class KnownBad(_Frozen):
    """A version, flag or file refused, with the reason and the upstream report.

    ``cuda`` and ``llama_cpp`` rows list the affected ``versions`` and are checked against the pins;
    a ``flag`` row names the ``flag`` and is checked against every model (only those with an mmproj
    when ``with_mmproj``); a ``note`` row records a trap no field can express.
    """

    id: str
    kind: Literal["cuda", "llama_cpp", "flag", "note"]
    what: str
    why: str
    upstream: str | None = Field(default=None, pattern=r"^https://")
    versions: tuple[str, ...] = ()
    flag: str | None = None
    with_mmproj: bool = False

    @model_validator(mode="after")
    def _shape(self) -> KnownBad:
        if self.kind in ("cuda", "llama_cpp") and not self.versions:
            raise ValueError(f"known_bad {self.id}: a {self.kind} row lists the versions it refuses")
        if (self.kind == "flag") != (self.flag is not None):
            raise ValueError(f"known_bad {self.id}: `flag` is set on, and only on, a flag row")
        if self.with_mmproj and self.kind != "flag":
            raise ValueError(f"known_bad {self.id}: with_mmproj qualifies a flag row only")
        return self


class StackTuple(_Frozen):
    """The stack a measurement ran on. A field not recorded is ``None`` and proves nothing."""

    llama_cpp_build: str | None = None
    cuda: str | None = None
    llama_swap: str | None = None
    driver: str | None = None


class Table(_Frozen):
    """A measurement table: named columns and rows of cells, with the cells' unit."""

    unit: str | None = None
    columns: tuple[str, ...] = Field(min_length=1)
    rows: tuple[tuple[str, ...], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _rectangular(self) -> Table:
        for row in self.rows:
            if len(row) != len(self.columns):
                raise ValueError(f"row {list(row)} has {len(row)} cells for {len(self.columns)} columns")
        return self


class Evidence(_Frozen):
    """A measured claim: what was found, how, when, on which tuple, and the numbers."""

    id: str
    claim: str
    date: dt.date
    method: str | None = None
    models: tuple[str, ...] = ()
    measured_on: StackTuple
    table: Table


class Matrix(_Frozen):
    """llama-swap's concurrency matrix: short names for model ids, and the sets that may co-reside."""

    vars: dict[str, str]
    sets: dict[str, str]


class Swap(_Frozen):
    """Settings only the llama-swap target reads."""

    health_check_timeout: int | None = Field(default=None, gt=0)
    log_level: Literal["debug", "info", "warn", "error"] | None = None
    matrix: Matrix | None = None


class Smoke(_Frozen):
    """What the hosted CPU smoke boots: a small public model run with ``target``'s flags."""

    target: str
    gguf: Artifact
    mmproj: Artifact | None = None

    @model_validator(mode="after")
    def _pinned(self) -> Smoke:
        for a in (self.gguf, self.mmproj):
            if a is not None and (a.revision is None or not re.fullmatch(r"[0-9a-f]{40}", a.revision)):
                raise ValueError(f"smoke {a.file}: pin the repository revision (a 40-hex commit)")
        return self


class Profile(_Frozen):
    """A whole profile manifest."""

    profile_format: Literal[1]
    name: str
    summary: str
    hardware: Hardware
    pins: Pins
    models: tuple[Model, ...] = Field(min_length=1)
    known_bad: tuple[KnownBad, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    swap: Swap = Swap()
    smoke: Smoke

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError(f"profile name {v!r}: lower-case letters, digits, '.', '_' or '-'")
        return v

    @model_validator(mode="after")
    def _references(self) -> Profile:
        ids = [m.id for m in self.models]
        names = ids + [a for m in self.models for a in m.aliases]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"model ids and aliases must be unique: {dupes}")
        for rows, what in ((self.known_bad, "known_bad"), (self.evidence, "evidence")):
            row_ids = [r.id for r in rows]
            if len(set(row_ids)) != len(row_ids):
                raise ValueError(f"{what} ids must be unique")
        for e in self.evidence:
            missing = sorted(set(e.models) - set(ids))
            if missing:
                raise ValueError(f"evidence {e.id} names unknown models {missing}")
        if self.swap.matrix is not None:
            unknown = sorted(set(self.swap.matrix.vars.values()) - set(ids))
            if unknown:
                raise ValueError(f"swap.matrix.vars names unknown models {unknown}")
        target = self.model(self.smoke.target)
        if target is None or target.role != "chat":
            raise ValueError(f"smoke.target {self.smoke.target!r} is not a chat model of this profile")
        return self

    def model(self, model_id: str) -> Model | None:
        """The model called ``model_id``, if the profile has one."""
        return next((m for m in self.models if m.id == model_id), None)


class ProfileError(Exception):
    """A manifest that does not parse or does not validate (an answer about the file, exit 1)."""


def loads(text: str) -> Profile:
    """Parse and validate a manifest's text.

    Raises:
        ProfileError: the text is not TOML, or does not satisfy the schema.
    """
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ProfileError(f"not TOML: {e}") from e
    try:
        return Profile.model_validate(data)
    except ValueError as e:
        raise ProfileError(str(e)) from e


def load(path: Path) -> Profile:
    """Read and validate a manifest file.

    Raises:
        OSError: the file cannot be read (could not look, exit 2).
        ProfileError: the file is not a valid manifest.
    """
    return loads(path.read_text(encoding="utf-8"))
