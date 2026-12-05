"""The workspace's one pytest hook: which CONTRACT suites a run includes.

A contract test proves an adapter against the REAL dependency (a server, a binary, an upstream
API) and is marked `@pytest.mark.contract("<id>")`, an id from `ci/contracts.toml`. With no
`--contracts` option every test runs (a local run, a push to base, the nightly). CI's affected
mode passes `--contracts=<ids>` (or `none`): a marked test whose id is not listed is DESELECTED,
reported in pytest's own count and named in the summary, never skipped in silence. The decision
itself (the digest of the suite's inputs) is `ci/affected.py`'s, with its selftest in
`tests/test_ci_affected.py`. An id this run does not know is a usage error, not an empty match.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

_KNOWN = Path(__file__).with_name("ci") / "contracts.toml"
_KEY = pytest.StashKey[list[str]]()


def pytest_addoption(parser: pytest.Parser) -> None:
    """`--contracts`."""
    parser.addoption(
        "--contracts",
        default=None,
        help="comma list of contract-suite ids to run (ci/contracts.toml), `all`, or `none`; default all",
    )


def _known() -> set[str]:
    return {row["id"] for row in tomllib.loads(_KNOWN.read_text(encoding="utf-8")).get("contract", [])}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Deselect the contract tests whose id `--contracts` does not list."""
    want = config.getoption("--contracts")
    if want is None or want == "all":
        return
    keep = set() if want == "none" else {w.strip() for w in want.split(",") if w.strip()}
    unknown = keep - _known()
    if unknown:
        raise pytest.UsageError(f"--contracts: unknown id(s) {sorted(unknown)}; see {_KNOWN}")
    selected: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        marks = [m.args[0] for m in item.iter_markers("contract") if m.args]
        (dropped if marks and not set(marks) & keep else selected).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = selected
        config.stash[_KEY] = sorted({m.args[0] for i in dropped for m in i.iter_markers("contract")})


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter, config: pytest.Config) -> None:
    """Name the contract suites this run left out."""
    ids = config.stash.get(_KEY, [])
    if ids:
        terminalreporter.write_line(
            f"contract suites NOT run (inputs unchanged, ci/affected.py): {', '.join(ids)}", yellow=True
        )
