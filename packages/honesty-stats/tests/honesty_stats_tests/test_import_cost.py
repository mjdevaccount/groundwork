"""Import cost: `import honesty_stats` loads no submodule, no scipy and no arch; no module loads arch.

Each import runs in a fresh interpreter: this pytest process already holds scipy and arch, so an
in-process `sys.modules` check could never fire.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

import honesty_stats

_PROBE = """
import importlib, sys
importlib.import_module(sys.argv[1])
heavy = ("scipy", "arch", "statsmodels", "pandas")
print(",".join(sorted({m.split(".")[0] for m in sys.modules if m.split(".")[0] in heavy})))
"""

#: Modules whose import loads none of scipy, arch, statsmodels or pandas (scipy and the extra are
#: imported inside the functions that need them). Every module but `basic`, `sharpe` and `pbo`,
#: which import scipy at module level by design.
LIGHT = (
    "honesty_stats",
    "honesty_stats.multitest",
    "honesty_stats.sample_weighting",
    "honesty_stats.coverage",
    "honesty_stats.trials",
    "honesty_stats.rank",
    "honesty_stats.dependence",
    "honesty_stats.cluster_auc",
    "honesty_stats.mcs",
    "honesty_stats.snooping",
    "honesty_stats.agreement",
    "honesty_stats.baseline",
    "honesty_stats.conformal",
    "honesty_stats.purged_cv",
    "honesty_stats.forecast",
    "honesty_stats.sequential",
    "honesty_stats.proportions",
    "honesty_stats.separation",
    "honesty_stats.investing",
    "honesty_stats.verdict",
)


def _heavy_loaded_by(module: str) -> str:
    out = subprocess.run(
        [sys.executable, "-c", _PROBE, module], capture_output=True, text=True, check=True, timeout=120
    )
    return out.stdout.strip()


@pytest.mark.parametrize("module", LIGHT)
def test_import_loads_nothing_heavy(module: str) -> None:
    assert _heavy_loaded_by(module) == "", f"{module} loaded a heavy dependency at import"


def test_the_probe_can_fire() -> None:
    assert _heavy_loaded_by("honesty_stats.basic") == "scipy"


def test_the_package_loads_a_submodule_on_first_access() -> None:
    assert honesty_stats.trials.effective_trials([[1.0]]) == 1.0
    assert "trials" in dir(honesty_stats)
    assert set(honesty_stats.__all__) - {"__version__"} <= set(dir(honesty_stats))
    with pytest.raises(AttributeError, match="no attribute 'nope'"):
        _ = honesty_stats.nope
