"""Content packs -- a prompt pack as a versioned artifact with ONE identity, `pack_sha`.

A content pack is an llm-ports frozen-sha prompt pack (`<root>/<id>/`, loaded by `llm_ports.prompts`
from the pack roots the plugins register -- this module adds no second registry) PLUS:

    agent.yaml          a pydantic-ai `AgentSpec`: name, model, model settings, output schema,
                        metadata. A GENERATED SNAPSHOT of the pack's Role and output model
                        (`expected_spec`, rendered by the domain's own write step), never the
                        constructor of an agent; the domain's tests pin it. No string
                        in it may hold a template marker: AgentSpec reads `{{` as Handlebars.
    output.schema.json  the manifest's `output_schema` class as JSON schema, committed (absent for
                        a prose pack), drift-checked at every load
    grader dataset      a pydantic_evals `Dataset` over the pack's golden set (None when it has none);
                        the golden FILE is validated at load, the Dataset built on first access

    pack_sha = sha256 over the FILE BYTES, each part `<name>NUL<len>NUL<bytes>`, in this order:
               pack.yaml, each template in manifest order, agent.yaml, output.schema.json, the
               golden file -- an absent part is the literal `none` -- first 16 hex

so a prompt edit, a model swap, a schema change or a relabelled golden set is a NEW sha, and grades
written under one never mix with another's -- while a pydantic-ai upgrade that changes nothing in
the files changes nothing in the sha (a model_dump would move with every new default).
`ContentPack.stamp()` is the llm-ports stamp plus `pack_sha`; `stamp_str()` is
`<id>@<version>+<pack_sha>`.

FAILS LOUD. A `packs: [name@version]` ref whose pack is missing, whose manifest version differs,
whose agent.yaml is absent/unparseable, or whose agent.yaml disagrees with the live output model
raises ContentPackInvalid -- at the registry's boot load, so a stamp can never name a spec the
code no longer runs. (Commit pack files with LF line endings, so every checkout hashes the same
bytes.)

LAZY FRAMEWORKS: pydantic_evals and pydantic-ai (AgentSpec) are imported where they are
CALLED -- `ContentPack.dataset`, `expected_spec`, `_read_spec` -- never at module
import, so a process that only reads the registry does not load an eval framework.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from llm_ports import prompts as prompt_packs
from pydantic import BaseModel

from content_data.registry.model import template_marker

if TYPE_CHECKING:
    from pydantic_ai.agent.spec import AgentSpec  # noqa: TC004 -- the [evals] extra; tests/test_dataclass_hints.py EXEMPT
    from pydantic_evals import Dataset

AGENT_SPEC = "agent.yaml"
OUTPUT_SCHEMA = "output.schema.json"
REGENERATE = "re-render it from the live model (`render_schema`, `expected_spec`)"


class ContentPackInvalid(ValueError):
    """A content pack that cannot be stamped honestly. The message names the pack and the defect."""


@dataclass(frozen=True)
class ContentPack:
    pack: prompt_packs.Pack
    spec: AgentSpec
    output_schema: dict[str, Any] | None
    golden_items: tuple[dict[str, Any], ...] | None  # validated at load; the Dataset is built lazily
    pack_sha: str

    @cached_property
    def dataset(self) -> Dataset[Any, Any, Any] | None:
        """The golden set as a pydantic_evals Dataset, built on first access (the import is here)."""
        return None if self.golden_items is None else _dataset(self.pack, self.golden_items)

    @property
    def id(self) -> str:
        return self.pack.id

    @property
    def version(self) -> str:
        return self.pack.manifest.version

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    def stamp(self) -> dict[str, str]:
        """The llm-ports stamp (`pack`, `version`, `sha` = the template sha) plus `pack_sha`."""
        return {**self.pack.stamp(), "pack_sha": self.pack_sha}

    def stamp_str(self) -> str:
        return f"{self.id}@{self.version}+{self.pack_sha}"


def parse_ref(ref: str) -> tuple[str, str]:
    name, _, version = ref.partition("@")
    if not name or not version:
        raise ContentPackInvalid(f"pack ref {ref!r} must be name@<major>.<minor>.<patch>")
    return name, version


def output_model(pack: prompt_packs.Pack) -> type[BaseModel] | None:
    """The manifest's `output_schema` class (`pkg.mod:Name` or `pkg.mod.Name`), or None for prose."""
    dotted = pack.manifest.output_schema
    if dotted is None:
        return None
    mod, _, name = dotted.rpartition(":") if ":" in dotted else dotted.rpartition(".")
    try:
        obj = getattr(importlib.import_module(mod), name)
    except (ImportError, AttributeError) as exc:
        raise ContentPackInvalid(f"{pack.id}: output_schema {dotted!r} does not resolve: {exc}") from exc
    if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
        raise ContentPackInvalid(f"{pack.id}: output_schema {dotted!r} is not a pydantic model")
    return obj


def golden_items(pack: prompt_packs.Pack) -> tuple[dict[str, Any], ...] | None:
    """The pack's golden items, validated (a list of objects). The golden file lives INSIDE the pack
    (the image carries it); None when the manifest names none. No eval framework is imported."""
    golden = pack.manifest.golden
    if golden is None:
        return None
    path = pack.dir / Path(golden).name
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContentPackInvalid(f"{pack.id}: golden {golden!r} unreadable: {type(exc).__name__}: {exc}") from exc
    items = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ContentPackInvalid(f"{pack.id}: golden {golden!r} holds no list of items")
    return tuple(items)


def _dataset(pack: prompt_packs.Pack, items: Sequence[dict[str, Any]]) -> Dataset[Any, Any, Any]:
    from pydantic_evals import Case, Dataset  # lazy: the eval framework loads where it is used

    cases = [
        Case(
            name=str(it.get("id", n)),
            inputs={k: v for k, v in it.items() if k not in ("id", "expected")},
            expected_output=it.get("expected"),
        )
        for n, it in enumerate(items)
    ]
    return Dataset(name=f"{pack.id}@{pack.manifest.version}", cases=cases)


def parts_sha(parts: Iterable[tuple[str, bytes | None]], *, n: int = 16) -> str:
    """sha256 hex over ordered `(name, bytes)` parts, each `<name>NUL<len>NUL<bytes>`, truncated to n.
    None is the literal `none`. Length-prefixed, so moving bytes across a part boundary is a new sha."""
    h = hashlib.sha256()
    for name, data in parts:
        body = b"none" if data is None else data
        h.update(name.encode("utf-8") + bytes([0]) + str(len(body)).encode("ascii") + bytes([0]) + body)
    return h.hexdigest()[:n]


def compute_sha(files: Sequence[tuple[str, bytes | None]]) -> str:
    """pack_sha over the parts IN ORDER: `parts_sha` (sha256 over `<name>NUL<len>NUL<bytes>` per part,
    None = `none`, 16 hex) -- one hashing spelling."""
    return parts_sha(files)


def render_schema(model: type[BaseModel] | None) -> str | None:
    """output.schema.json's text for an output model (None for a prose pack): what --write commits."""
    if model is None:
        return None
    return json.dumps(model.model_json_schema(), indent=2, ensure_ascii=False) + "\n"


def pack_files(pack: prompt_packs.Pack) -> list[tuple[str, bytes | None]]:
    """The parts pack_sha hashes, in invariant-8 order, read from disk as bytes."""

    def read(name: str) -> bytes | None:
        path = pack.dir / name
        return path.read_bytes() if path.is_file() else None

    golden = Path(pack.manifest.golden).name if pack.manifest.golden else "golden"
    return [
        (prompt_packs.MANIFEST, read(prompt_packs.MANIFEST)),
        *((f, read(f)) for f in pack.manifest.templates.values()),
        (AGENT_SPEC, read(AGENT_SPEC)),
        (OUTPUT_SCHEMA, read(OUTPUT_SCHEMA)),
        (golden, read(golden)),
    ]


def expected_spec(pack: prompt_packs.Pack, roles: Sequence[Any], *, wire: str) -> AgentSpec:
    """The AgentSpec a pack's agent.yaml must hold: built from the Role(s) that name the pack (their
    model + pydantic-ai ModelSettings must agree), the provider `wire` every model rides (the
    domain's) and the live output model. PURE given its inputs."""
    from pydantic_ai.agent.spec import AgentSpec  # lazy: pydantic-ai loads where it is used

    settings = {json.dumps(r.model_settings(), sort_keys=True) for r in roles}
    models = {r.resolved_model for r in roles}
    if len(settings) > 1 or len(models) > 1:
        raise ContentPackInvalid(
            f"{pack.id}: roles {[r.name for r in roles]} name this pack with different "
            "model settings -- one pack, one spec"
        )
    model = output_model(pack)
    meta: dict[str, Any] = {"pack": pack.id, "version": pack.manifest.version, "roles": sorted(r.name for r in roles)}
    return AgentSpec(
        name=pack.id,
        model=f"{wire}:{next(iter(models))}" if models else None,
        model_settings=roles[0].model_settings() if roles else None,
        output_schema=model.model_json_schema() if model else None,
        metadata=meta,
    )


def _find(name: str, roots: Iterable[Path]) -> Path:
    hits = [r for r in roots if (r / name / prompt_packs.MANIFEST).is_file()]
    if not hits:
        raise ContentPackInvalid(f"{name}: no pack of that name under any registered pack root")
    if len(hits) > 1:
        raise ContentPackInvalid(f"{name}: a pack of that name under two roots {hits} -- one pack, one home")
    return hits[0]


def load(ref: str, roots: Iterable[Path]) -> ContentPack:
    """Resolve `name@version` against the registered pack roots and fingerprint it. Raises
    ContentPackInvalid naming the defect."""
    name, version = parse_ref(ref)
    root = _find(name, roots)
    try:
        pack = prompt_packs.load(name, root)
    except prompt_packs.PromptPackInvalid as exc:
        raise ContentPackInvalid(str(exc)) from exc
    if pack.manifest.version != version:
        raise ContentPackInvalid(
            f"{ref}: the pack is at {pack.manifest.version} -- bump the pin in content.yaml "
            "with the pack, so the change is a reviewed edit"
        )
    spec = _read_spec(ref, pack.dir / AGENT_SPEC)
    model = output_model(pack)
    schema = model.model_json_schema() if model else None
    if spec.output_schema != schema or (spec.metadata or {}).get("version") != version:
        raise ContentPackInvalid(
            f"{ref}: {AGENT_SPEC} is stale against the pack (output schema or version) -- regenerate it: {REGENERATE}"
        )
    on_disk = pack.dir / OUTPUT_SCHEMA
    if (on_disk.read_text(encoding="utf-8") if on_disk.is_file() else None) != render_schema(model):
        raise ContentPackInvalid(
            f"{ref}: {OUTPUT_SCHEMA} is stale against the output model (or present for a "
            f"prose pack) -- regenerate it: {REGENERATE}"
        )
    return ContentPack(
        pack=pack,
        spec=spec,
        output_schema=schema,
        golden_items=golden_items(pack),
        pack_sha=compute_sha(pack_files(pack)),
    )


def _read_spec(ref: str, path: Path) -> AgentSpec:
    """The pack's agent.yaml as pydantic-ai's AgentSpec -- the DATA model only (an AgentSpec carries no
    typed output and no tools, content-config invariant 7), never the constructor of an agent."""
    from pydantic_ai.agent.spec import AgentSpec  # lazy: pydantic-ai loads where it is used

    if not path.is_file():
        raise ContentPackInvalid(f"{ref}: no {AGENT_SPEC} -- a content pack is an AgentSpec ({REGENERATE})")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ContentPackInvalid(f"{ref}: {AGENT_SPEC} unreadable: {type(exc).__name__}: {exc}") from exc
    if found := template_marker(raw):  # AgentSpec would make `{{` a Handlebars TemplateStr
        raise ContentPackInvalid(
            f"{ref}: {AGENT_SPEC} holds template marker {found[0]!r} in {found[1][:80]!r} "
            "-- a pack has ONE template language (the Jinja2 templates)"
        )
    try:
        return AgentSpec.from_file(path)
    except Exception as exc:  # pydantic ValidationError, a UserError: all one defect, named
        raise ContentPackInvalid(f"{ref}: {AGENT_SPEC} invalid: {type(exc).__name__}: {exc}") from exc
