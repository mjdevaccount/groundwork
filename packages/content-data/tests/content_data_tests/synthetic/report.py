"""A hand-built pack report (`content_data.contract.PackReport`): `platform_kit.packs.Packs`' three
mappings, so a suite holds the pack path without installing a pack."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pack_contracts.contract import ContractVersion

Key = tuple[str, str]


@dataclass(frozen=True)
class Report:
    contributions: Mapping[Key, object]
    owner: Mapping[Key, str]
    pins: Mapping[str, Mapping[str, ContractVersion]] = field(default_factory=dict)


def report(
    contributions: Mapping[Key, object],
    pack: str = "house-pack",
    *,
    pin: ContractVersion | None = CONTENT_CONTRACT,
) -> Report:
    """Every contribution owned by `pack`, which pins `content` at `pin` (None = pins nothing)."""
    return Report(
        dict(contributions),
        dict.fromkeys(contributions, pack),
        {pack: {} if pin is None else {CONTRACT_ID: pin}},
    )
