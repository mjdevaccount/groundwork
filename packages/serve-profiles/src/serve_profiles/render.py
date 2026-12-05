r"""Two renders of one profile, both upstream formats, both written as text (golden-file tested).

- `llama_swap`: a llama-swap ``config.yaml``. Each model's ``cmd`` is a YAML folded scalar, so
  EVERY line in it is data: a ``#`` line there would become literal server arguments. The schema
  refuses ``#`` in any flag, and no comment is ever written inside a ``cmd``.
- `presets`: a llama.cpp router presets INI for ``llama-server --models-preset FILE``. Keys are the
  option names without leading dashes (short forms are accepted upstream too), a bare switch is
  ``= true``, and ``[*]`` holds the options every model shares with the same value. The router owns
  each instance's host, port and alias, so the INI carries none of those but ``alias`` (which the
  router reads for routing), and llama-swap's ttl and matrix have no INI form.

Host values are inputs (`Host`), never part of the profile: the paths, the port, and the extra
aliases one host's clients call a model by. A path is joined with ``\`` when the
directory given contains one, else with ``/``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping  # `Host` is a dataclass: its annotations resolve at runtime
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from serve_profiles.rules import proof
from serve_profiles.schema import check_alias

if TYPE_CHECKING:
    from serve_profiles.schema import Artifact, Flag, Model, Profile

_PLAIN = re.compile(r"^[A-Za-z0-9_./\\~@+-][A-Za-z0-9_./\\~@+:-]*$")
#: A host path both targets can carry in one argument: an INI value ends at `#` or `;`.
_HOST_PATH = re.compile(r"^[^\s#;]+$")


@dataclass(frozen=True)
class Host:
    """The values that belong to one host, not to the profile.

    Attributes:
        server: the llama-server binary (llama-swap target only).
        models_dir: the directory holding the GGUF files.
        logs_dir: where a model with ``log = true`` writes its log; ``None`` writes no log file.
        port: llama-swap's first upstream port (``startPort``); the router's is its own argument.
        aliases: model id -> more names this host's clients call it by, after the profile's own.
    """

    models_dir: str
    server: str | None = None
    logs_dir: str | None = None
    port: int | None = None
    aliases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name, value in (("models_dir", self.models_dir), ("server", self.server), ("logs_dir", self.logs_dir)):
            if value is not None and not _HOST_PATH.match(value):
                raise ValueError(f"{name} {value!r}: a non-empty path with no whitespace, '#' or ';'")
        if self.port is not None and not 0 < self.port < 65536:
            raise ValueError(f"port {self.port}: not a TCP port")


def _join(directory: str, name: str) -> str:
    sep = "\\" if "\\" in directory else "/"
    return directory.rstrip("/\\") + sep + name


def _scalar(value: str) -> str:
    """A YAML scalar: plain when it is unambiguous, else double-quoted (JSON is valid YAML)."""
    if (
        _PLAIN.match(value)
        and not value.endswith(":")
        and value.lower() not in {"true", "false", "null", "yes", "no", "~"}
    ):
        return value
    return json.dumps(value)


def _aliases(profile: Profile, host: Host) -> dict[str, tuple[str, ...]]:
    """Every model's aliases: the profile's, then the host's; refuses an unknown id or a clash."""
    unknown = sorted(set(host.aliases) - {m.id for m in profile.models})
    if unknown:
        raise ValueError(f"aliases for models the profile does not have: {unknown}")
    out = {m.id: m.aliases + tuple(check_alias(a) for a in host.aliases.get(m.id, ())) for m in profile.models}
    names = [*out, *(a for names in out.values() for a in names)]
    clashes = sorted({n for n in names if names.count(n) > 1})
    if clashes:
        raise ValueError(f"model ids and aliases must be unique: {clashes}")
    return out


def _status_lines(profile: Profile) -> list[str]:
    p, verdict = profile.pins, proof(profile)
    tuple_text = f"llama.cpp {p.llama_cpp_release} ({p.llama_cpp_build}), CUDA {p.cuda}, llama-swap {p.llama_swap}"
    lines = [
        f"Rendered by serve-profiles from profile {profile.name}"
        f" ({profile.hardware.vram_gb} GB {profile.hardware.arch}).",
        "Do not edit: edit the profile and render again.",
        f"Tuple: {tuple_text}.",
    ]
    if verdict.status == "unproven":
        lines.append("Status: UNPROVEN -- no evidence row was measured on this exact tuple.")
    else:
        lines.append(f"Status: PROVEN by {', '.join(e.id for e in verdict.rows)}.")
    for e in profile.evidence:
        t = e.measured_on
        on = ", ".join(
            f"{k} {v if v is not None else 'unknown'}"
            for k, v in (("llama.cpp", t.llama_cpp_build), ("CUDA", t.cuda), ("llama-swap", t.llama_swap))
        )
        lines.append(f"Evidence {e.id} ({e.date.isoformat()}; {on}): {e.claim}")
    # One physical line each: a line break in free text would end the comment and leave the rest as
    # a YAML key or an INI line upstream parses.
    return [" ".join(line.split()) for line in lines]


def _macro_path(host: Host, artifact: Artifact) -> str:
    return "${models}" + ("\\" if "\\" in host.models_dir else "/") + artifact.file


def _log_path(host: Host, model: Model) -> str | None:
    if not model.log or host.logs_dir is None:
        return None
    return _join(host.logs_dir, f"{model.id}.log")


def llama_swap(profile: Profile, host: Host) -> str:
    """The llama-swap ``config.yaml`` for ``profile`` on ``host``.

    Raises:
        ValueError: ``host.server`` is not set (the swap config launches the binary itself), or a
            host alias names no model of the profile or clashes with an id or an alias.
    """
    if host.server is None:
        raise ValueError("the llama-swap target needs the server binary path")
    aliases = _aliases(profile, host)
    out = [f"# {line}" for line in _status_lines(profile)]
    out.append("")
    if profile.swap.health_check_timeout is not None:
        out.append(f"healthCheckTimeout: {profile.swap.health_check_timeout}")
    if profile.swap.log_level is not None:
        out.append(f"logLevel: {profile.swap.log_level}")
    if host.port is not None:
        out.append(f"startPort: {host.port}")
    out += ["", "macros:", f"  server: {_scalar(host.server)}", f"  models: {_scalar(host.models_dir)}", "", "models:"]
    for i, m in enumerate(profile.models):
        if i:
            out.append("")
        cmd = ["${server}", "--port ${PORT}", f"--model {_macro_path(host, m.gguf)}"]
        if m.mmproj is not None:
            cmd.append(f"--mmproj {_macro_path(host, m.mmproj)}")
        cmd += [f.text() for f in m.flags]
        log = _log_path(host, m)
        if log is not None:
            cmd.append(f"--log-file {log}")
        out += [f"  {_scalar(m.id)}:", "    cmd: >", *(f"      {c}" for c in cmd)]
        if aliases[m.id]:
            out += ["    aliases:", *(f"      - {_scalar(a)}" for a in aliases[m.id])]
        if m.ttl is not None:
            out.append(f"    ttl: {m.ttl}")
    matrix = profile.swap.matrix
    if matrix is not None:
        out += ["", "matrix:", "  vars:", *(f"    {_scalar(k)}: {_scalar(v)}" for k, v in matrix.vars.items())]
        out += ["  sets:", *(f"    {_scalar(k)}: {json.dumps(v)}" for k, v in matrix.sets.items())]
    preload = [m.id for m in profile.models if m.residency == "resident"]
    if preload:
        out += ["", "hooks:", "  on_startup:", "    preload:", *(f"      - {_scalar(i)}" for i in preload)]
    return "\n".join(out) + "\n"


def _ini_value(flag: Flag) -> str:
    return "true" if flag.value is None else flag.value


def presets(profile: Profile, host: Host) -> str:
    """The llama.cpp router presets INI for ``profile`` on ``host``.

    Raises:
        ValueError: a host alias names no model of the profile, or clashes with an id or an alias.
    """
    aliases = _aliases(profile, host)
    out = [f"; {line}" for line in _status_lines(profile)]
    out.append(
        f"; Launch: llama-server --models-preset <this file>{f' --port {host.port}' if host.port is not None else ''}"
    )
    out += ["", "version = 1", ""]
    first = profile.models[0].flags
    shared = [f for f in first if all(m.flag(f.name) == f for m in profile.models[1:])]
    out += ["; options every model in the profile sets to the same value", "[*]"]
    out += [f"{f.name.lstrip('-')} = {_ini_value(f)}" for f in shared]
    for m in profile.models:
        out += ["", f"[{m.id}]", f"model = {_join(host.models_dir, m.gguf.file)}"]
        if m.mmproj is not None:
            out.append(f"mmproj = {_join(host.models_dir, m.mmproj.file)}")
        if aliases[m.id]:
            out.append(f"alias = {','.join(aliases[m.id])}")
        if m.residency == "resident":
            out.append("load-on-startup = true")
        out += [f"{f.name.lstrip('-')} = {_ini_value(f)}" for f in m.flags if f not in shared]
        log = _log_path(host, m)
        if log is not None:
            out.append(f"log-file = {log}")
    return "\n".join(out) + "\n"
