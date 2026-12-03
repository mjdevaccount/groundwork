"""The store contracts hold on this package's own stores, and each check can fire."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from learn_kit._types import RowRead, Written
from learn_kit.registry import JsonlModelRegistry, MemoryModelRegistry
from learn_kit.stores import JsonlRunLedger, MemoryRunLedger
from learn_kit_tests._store_contract import (
    check_model_registry,
    check_run_ledger,
    check_unavailable_model_registry,
    check_unavailable_run_ledger,
)

if TYPE_CHECKING:
    from pathlib import Path


async def test_the_reference_stores_pass(tmp_path: Path) -> None:
    await check_run_ledger(MemoryRunLedger())
    await check_run_ledger(JsonlRunLedger(tmp_path / "runs.jsonl"))
    await check_model_registry(MemoryModelRegistry())
    await check_model_registry(JsonlModelRegistry(tmp_path / "models.jsonl"))


async def test_a_storage_that_is_gone_is_reported(tmp_path: Path) -> None:
    gone = tmp_path / "a-directory"  # a directory where the file should be: every read and write fails
    gone.mkdir()
    await check_unavailable_run_ledger(JsonlRunLedger(gone))
    await check_unavailable_model_registry(JsonlModelRegistry(gone))


class _Forgetful(MemoryRunLedger):
    """Writes, then reads nothing back: the round trip must fail."""

    async def latest(self, kind: str, **_: Any) -> RowRead:
        return RowRead(None, "ok")


class _QuietlyEmpty(MemoryRunLedger):
    """A broken store that says "ok, no rows": the broken-storage check must fail."""

    async def append(self, kind: str, **_: Any) -> Written:
        return Written(0, "unavailable", "down")


async def test_each_check_can_fire(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="read as"):
        await check_run_ledger(_Forgetful())
    with pytest.raises(AssertionError, match="latest returned"):
        await check_unavailable_run_ledger(_QuietlyEmpty())
    with pytest.raises(AssertionError, match="register returned"):
        await check_unavailable_model_registry(MemoryModelRegistry())
    registry = JsonlModelRegistry(tmp_path / "models.jsonl")
    await registry.register("contract-fixed", model={})
    with pytest.raises(AssertionError, match="an unknown"):
        await check_model_registry(_Named(registry))


class _Named:
    """A registry whose every name is one fixed name: an unknown model is never unknown."""

    def __init__(self, inner: JsonlModelRegistry) -> None:
        self._inner = inner

    def __getattr__(self, attr: str) -> Any:
        method = getattr(self._inner, attr)

        def call(name: str, *args: Any, **kwargs: Any) -> Any:
            return method("contract-fixed", *args, **kwargs)

        return call
