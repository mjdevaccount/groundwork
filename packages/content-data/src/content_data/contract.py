"""The CONTENT contract: one contract every content pack follows, however deep it goes.

A content pack is a pack-contracts pack (manifest + plugin, one hook) that pins this contract in its
manifest, `contracts = {content = "1.0"}`, and contributes through pack-contracts' one hook. Each
capability is a contribution KIND: a slug, the Protocol or frozen value type a contribution of that
kind must be, its tier, and the content-contract version that added it. A pack's DEPTH is the set
of kinds it provides; a shallow pack provides the core, a deep one adds optional kinds. A kind a
pack uses but another provides is a manifest `needs`, as for any pack-contracts key.

    report = load_packs(pin=pin, contracts=SPEAKS)             # the host speaks this contract
    found = check(report.contributions, report.owner)          # every content_* contribution, held to its kind

Kinds in 1.0 (each already has a producer and a consumer; a kind enters the contract in the MINOR
whose adoption step first uses it, never as a guess frozen in a ledger):

    content_config         core   `registry.configs.ContentConfig`: the domain's content.yaml, model, built-ins
    content_source_kind    core   `registry.plugins.SourceKind`: a `kind:` content.yaml may name (was a hook)
    content_prompt_packs   core   `registry.plugins.PromptPacks`: a prompt-pack root (was a hook)

VERSIONING: `CONTENT_CONTRACT` is `MAJOR.MINOR` on its own committed ledger (`contract-ledger.json`),
held by pack-contracts' rule (`pack_contracts.surface.verify_ledger` with this module's
`evolution_errors`). A MINOR only adds: a new kind, a DEFAULTED field on a value type, an optional
kind promoted to core. Everything else is a MAJOR: a kind removed, renamed or re-typed, a Protocol
member added or changed (a runtime Protocol cannot hold an optional member, so new depth inside a
capability is a NEW kind), a field's type or default changed. A pack's pin is a range (`1.2` = at
least 1.2, below 2.0), checked by the pack loader before any pack code runs.

`python -m content_data.contract surface` prints the live entry the ledger must end with.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from content_data.registry import configs, plugins
from content_data.registry.loader import ContentRegistryError
from pack_contracts.contract import ContractVersion
from pack_contracts.surface import load_ledger, protocol_surface, verify_ledger

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "CONTENT_CONTRACT",
    "CONTRACT_ID",
    "KINDS",
    "LEDGER_RESOURCE",
    "PREFIX",
    "SPEAKS",
    "Kind",
    "check",
    "evolution_errors",
    "ledger_errors",
    "live_surface",
    "main",
]

#: the contract's id: the key a pack's manifest pins it under, and the host's `contracts=` key
CONTRACT_ID = "content"
CONTENT_CONTRACT: ContractVersion = ContractVersion(1, 0)
#: what a host passes the pack loader to speak this contract (`load_packs(contracts=SPEAKS)`)
SPEAKS: Mapping[str, ContractVersion] = MappingProxyType({CONTRACT_ID: CONTENT_CONTRACT})
#: every kind of this contract starts with it; a `content_*` kind not in KINDS is refused
PREFIX = "content_"
LEDGER_RESOURCE = "contract-ledger.json"
Tier = Literal["core", "optional"]


@dataclass(frozen=True)
class Kind:
    """One capability: its slug, tier, the version that added it, and the type a contribution of it
    must be (a runtime-checkable Protocol, or a frozen dataclass value type)."""

    name: str
    tier: Tier
    since: ContractVersion
    shape: type


KINDS: Mapping[str, Kind] = MappingProxyType(
    {
        k.name: k
        for k in (
            Kind(configs.KIND, "core", ContractVersion(1, 0), configs.ContentConfig),
            Kind(plugins.SOURCE_KIND, "core", ContractVersion(1, 0), plugins.SourceKind),
            Kind(plugins.PROMPT_PACKS, "core", ContractVersion(1, 0), plugins.PromptPacks),
        )
    }
)


def check(
    contributions: Mapping[tuple[str, str], object], owner: Mapping[tuple[str, str], str] | None = None
) -> dict[str, dict[str, object]]:
    """Every `content_*` contribution, by kind then name, each held to its kind; other kinds are not
    this contract's. Raises ContentRegistryError naming the key (and its pack, from `owner`) for a
    kind this contract does not define or a contribution that is not its kind's type."""
    own = owner or {}
    out: dict[str, dict[str, object]] = {}
    for key, thing in sorted(contributions.items(), key=lambda kv: kv[0]):
        kind, name = key
        if not kind.startswith(PREFIX):
            continue
        who = f" (pack {own[key]!r})" if key in own else ""
        spec = KINDS.get(kind)
        if spec is None:
            raise ContentRegistryError(
                f"{kind}/{name}{who}: content contract {CONTENT_CONTRACT} has no kind {kind!r} (kinds: {sorted(KINDS)})"
            )
        if kind == configs.KIND:
            configs.configs({key: thing}, own)  # the deep check: the file exists, the model is a SourceBase
        elif not isinstance(thing, spec.shape):
            raise ContentRegistryError(f"{kind}/{name}{who}: a {type(thing).__name__}, not a {spec.shape.__name__}")
        out.setdefault(kind, {})[name] = thing
    return out


def _value_surface(shape: type) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in dataclasses.fields(shape):
        entry: dict[str, Any] = {"annotation": str(f.type), "required": True}
        if f.default is not dataclasses.MISSING:
            entry |= {"required": False, "default": repr(f.default)}
        elif f.default_factory is not dataclasses.MISSING:
            entry |= {"required": False, "default": f"{getattr(f.default_factory, '__name__', '?')}()"}
        out[f.name] = entry
    return out


def _shape_surface(shape: type) -> dict[str, Any]:
    if dataclasses.is_dataclass(shape):
        return {"value": _value_surface(shape)}
    return {"protocol": protocol_surface(shape)[shape.__name__]}


def live_surface() -> dict[str, Any]:
    """The contract this distribution defines now, as a ledger entry."""
    return {
        "contract": str(CONTENT_CONTRACT),
        "id": CONTRACT_ID,
        "kinds": {
            n: {"tier": k.tier, "since": str(k.since), "shape": _shape_surface(k.shape)}
            for n, k in sorted(KINDS.items())
        },
    }


def evolution_errors(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Why `new` is NOT a compatible (minor) evolution of `old`; empty when it is."""
    errors: list[str] = []
    if new["id"] != old["id"]:
        errors.append(f"the contract id changed {old['id']!r} -> {new['id']!r}")
    for name, was in old["kinds"].items():
        now = new["kinds"].get(name)
        if now is None:
            errors.append(f"kind {name!r} was removed")
            continue
        if now["since"] != was["since"]:
            errors.append(f"kind {name!r}: since changed {was['since']} -> {now['since']}")
        if now["tier"] != was["tier"] and (was["tier"], now["tier"]) != ("optional", "core"):
            errors.append(
                f"kind {name!r}: tier {was['tier']} -> {now['tier']} (a minor only promotes optional to core)"
            )
        errors += _shape_errors(name, was["shape"], now["shape"])
    return errors


def _shape_errors(name: str, was: Mapping[str, Any], now: Mapping[str, Any]) -> list[str]:
    if set(was) != set(now):
        return [f"kind {name!r}: its shape changed between a Protocol and a value type"]
    if "protocol" in was:
        return [] if was == now else [f"kind {name!r}: a Protocol member was added, removed or changed"]
    old_f, new_f = was["value"], now["value"]
    errors = [f"kind {name!r}: field {f!r} was removed or changed" for f, d in old_f.items() if new_f.get(f) != d]
    added = sorted(f for f, d in new_f.items() if f not in old_f and d["required"])
    if added:
        errors.append(f"kind {name!r}: new required fields {added} (a minor adds only defaulted ones)")
    return errors


def ledger_errors(entries: Sequence[Mapping[str, Any]] | None = None) -> list[str]:
    """The committed ledger (or `entries`) held to the rule and to the live surface; empty when it holds."""
    held = load_ledger("content_data", LEDGER_RESOURCE) if entries is None else entries
    return verify_ledger(
        held,
        live_surface(),
        CONTENT_CONTRACT,
        evolve=evolution_errors,
        regenerate="python -m content_data.contract surface",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """`surface`: print the live entry. `verify`: exit 1 (each finding printed) unless the ledger holds."""
    parser = argparse.ArgumentParser(prog="python -m content_data.contract")
    parser.add_argument("command", choices=("surface", "verify"))
    args = parser.parse_args(argv)
    if args.command == "surface":
        sys.stdout.write(json.dumps(live_surface(), indent=2) + "\n")
        return 0
    errors = ledger_errors()
    for e in errors:
        print(e, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":  # pragma: no cover - `main` is tested in-process
    raise SystemExit(main())
