"""The install line for a missing optional dependency (internal).

Every adapter imports its fitting library inside `with extra("<name>"):`. Without the extra
installed, the import fails with the extra that fixes it rather than a bare module name.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


#: Where learn-kit is released. It is NOT on PyPI, and the name is unclaimed there: an install
#: line naming only `learn-kit[x]` sends pip to PyPI, where anyone who registers the name is
#: installed instead. So the hint always carries the git source (pin a `learn-kit-vX.Y.Z` tag).
SOURCE = "git+https://github.com/mjdevaccount/groundwork#subdirectory=packages/learn-kit"


@contextmanager
def extra(name: str) -> Iterator[None]:
    """Re-raise a `ModuleNotFoundError` inside the block with the extra that installs the module.

    Args:
        name: The `learn-kit` extra that provides the block's imports, e.g. `"sklearn"`.

    Raises:
        ModuleNotFoundError: The block's import failed. The message names the missing module and
            the extra; `name` and the cause are kept.
    """
    try:
        yield
    except ModuleNotFoundError as exc:
        raise ModuleNotFoundError(
            f"{exc.name} is not installed; install learn-kit with its `{name}` extra from its git "
            f"source, not PyPI: `learn-kit[{name}] @ {SOURCE}`",
            name=exc.name,
        ) from exc


# Internal: the adapters import `extra` by its path; it is no part of the public surface.
__all__: list[str] = []
