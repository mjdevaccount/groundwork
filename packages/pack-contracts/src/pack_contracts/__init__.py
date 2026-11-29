"""The contracts a pack is written against, and nothing that runs one.

A PACK is an installed distribution that contributes to a host through two entry points of the same
name: a manifest file (read first, without importing the pack) and a pluggy plugin. A pack depends
on THIS distribution only, never on the host's loader.

- `contract`: `CONTRACT_VERSION` (one MAJOR.MINOR for hooks and manifest) and its rule, and the
  further contracts a library may define on top of it (1.1).
- `manifest`: `PackManifest` (id, version, contract, tier, provides, needs, contracts) and `Tier`.
- `discovery`: `MANIFEST_GROUP`, `read_manifests()` (no pack code imported, further contracts
  checked against `contracts=`), `NO_CONTRACTS`, `ManifestError`.
- `hooks`: `PROJECT_NAME`, `PLUGIN_GROUP`, `hookspec` / `hookimpl`, `PackSpec`, `Contribution`.
- `surface`: the contract surface and the committed ledger that holds the versioning rule.
- `schema`: the committed JSON Schema projection of `PackManifest`.

Standard library, pydantic and pluggy; nothing else.
"""

from importlib.metadata import version

from pack_contracts.contract import CONTRACT_VERSION, ContractVersion, parse_spoken, satisfies
from pack_contracts.discovery import (
    MANIFEST_GROUP,
    NO_CONTRACTS,
    ManifestError,
    ManifestRecord,
    Manifests,
    read_manifests,
)
from pack_contracts.hooks import (
    PLUGIN_GROUP,
    PROJECT_NAME,
    Contribution,
    PackSpec,
    contribution_key,
    hookimpl,
    hookspec,
)
from pack_contracts.manifest import PackManifest, Tier

__all__ = [
    "CONTRACT_VERSION",
    "MANIFEST_GROUP",
    "NO_CONTRACTS",
    "PLUGIN_GROUP",
    "PROJECT_NAME",
    "ContractVersion",
    "Contribution",
    "ManifestError",
    "ManifestRecord",
    "Manifests",
    "PackManifest",
    "PackSpec",
    "Tier",
    "__version__",
    "contribution_key",
    "hookimpl",
    "hookspec",
    "parse_spoken",
    "read_manifests",
    "satisfies",
]

__version__: str = version("pack-contracts")
