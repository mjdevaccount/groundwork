"""A job downstream of a skipped job is skipped too, unless its own `if:` says `always()`.

GitHub Actions evaluates a job with no `if:` as `success()`, and `success()` is false when ANY
ancestor in the `needs` graph was skipped, not only the direct one. So when a job runs past a
skipped dependency on purpose (`if: always() && ...`), every job after it must say `always()` too,
or the run ends green with its last jobs silently skipped. release.yml did exactly that: `build`
ran past the skipped `ci`, and `GitHub release` / `verify` were skipped on every tag whose commit was
already green on `base` -- nine tags in a row published nothing, each run green.
"""

from __future__ import annotations

import pathlib

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))


def _needs(job: dict[str, object]) -> list[str]:
    needs = job.get("needs", [])
    if isinstance(needs, str):
        return [needs]
    return [str(n) for n in needs] if isinstance(needs, list) else []


def stranded(jobs: dict[str, dict[str, object]]) -> list[str]:
    """Jobs that need a job running past a skip (its `if:` has `always()`) but lack `always()` themselves."""
    past_skip = {name for name, job in jobs.items() if "always()" in str(job.get("if", ""))}
    out = []
    changed = True
    while changed:  # a job after a past-skip job inherits the hazard, transitively
        changed = False
        for name, job in jobs.items():
            if name in past_skip or not any(n in past_skip for n in _needs(job)):
                continue
            if "always()" not in str(job.get("if", "")):
                out.append(name)
            past_skip.add(name)
            changed = True
    return sorted(out)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_job_is_stranded_behind_a_skip(path: pathlib.Path) -> None:
    jobs = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("jobs", {})
    assert stranded(jobs) == [], f"{path.name}: give these jobs `if: always() && needs.<dep>.result == 'success'`"


def test_the_check_fires_on_the_shape_that_published_nothing() -> None:
    jobs: dict[str, dict[str, object]] = {
        "gate": {},
        "ci": {"needs": "gate", "if": "needs.gate.outputs.verdict == 'none'"},
        "build": {"needs": ["gate", "ci"], "if": "always() && needs.gate.result == 'success'"},
        "release": {"needs": "build"},
        "verify": {"needs": "release"},
    }
    assert stranded(jobs) == ["release", "verify"]
    jobs["release"]["if"] = "always() && needs.build.result == 'success'"
    jobs["verify"]["if"] = "always() && needs.release.result == 'success'"
    assert stranded(jobs) == []
