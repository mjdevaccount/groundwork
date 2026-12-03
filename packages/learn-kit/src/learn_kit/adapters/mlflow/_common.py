"""What the MLflow ledger and registry share: the tag namespace, failure mapping, experiment lookup."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from learn_kit._extras import extra

with extra("mlflow"):
    from mlflow.exceptions import MlflowException

if TYPE_CHECKING:
    from mlflow import MlflowClient

    from learn_kit._types import StoreOutcome

#: The default prefix of every tag, experiment and artifact path the adapter writes.
NAMESPACE = "learn_kit"
_NAMESPACE = re.compile(r"[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*")


def checked_namespace(namespace: object) -> str:
    """Return `namespace` when it can prefix an MLflow tag key, else raise.

    Raises:
        ValueError: Not a non-empty string of letters, digits, `_` and `-`, in dot-separated parts.
    """
    if not isinstance(namespace, str) or not _NAMESPACE.fullmatch(namespace):
        raise ValueError(f"namespace must be dot-separated [A-Za-z0-9_-] parts, not {namespace!r}")
    return namespace


def outcome_of(exc: Exception) -> StoreOutcome:
    """Return what an MLflow failure means: MLflow refusing the input, or MLflow unusable."""
    if isinstance(exc, MlflowException) and exc.error_code == "INVALID_PARAMETER_VALUE":
        return "request_fault"
    return "unavailable"


def reason_of(exc: Exception) -> str:
    """Return a failure's reason text, cut to 500 characters."""
    return f"mlflow: {type(exc).__name__}: {exc}"[:500]


def has_code(exc: Exception, wanted: str) -> bool:
    """Return whether `exc` is an MLflow failure with the error code `wanted`."""
    return isinstance(exc, MlflowException) and exc.error_code == wanted


def experiment_id(client: MlflowClient, name: str, artifact_location: str | None, *, create: bool) -> str | None:
    """Return the id of the experiment `name`; create it when `create`, else None when it is absent.

    Raises:
        MlflowException: MLflow failed, or the experiment vanished after another writer created it.
    """
    found = client.get_experiment_by_name(name)
    if found is not None:
        return str(found.experiment_id)
    if not create:
        return None
    try:
        return str(client.create_experiment(name, artifact_location=artifact_location))
    except MlflowException as exc:
        if not has_code(exc, "RESOURCE_ALREADY_EXISTS"):
            raise
        again = client.get_experiment_by_name(name)  # another writer created it first
        if again is None:
            raise
        return str(again.experiment_id)


__all__: list[str] = []  # shared by the ledger and registry; no surface of its own
