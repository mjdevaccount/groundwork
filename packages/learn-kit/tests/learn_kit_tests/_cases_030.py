"""The seeded inputs of the 0.3.0 parity fixture (`parity_030_frozen.json`), one generator per family.

The fixture holds the outputs the earlier implementations returned on exactly these inputs, so the
inputs are rebuilt here from fixed seeds (the standard library's `random`, whose sequence is
stable across versions) rather than stored.
"""

from __future__ import annotations

import random
from typing import Any

#: Each hazard case: (spans, n_buckets, t_max or None).
HazardCase = tuple[list[dict[str, Any]], int, float | None]


def hazard_cases() -> list[HazardCase]:
    """Thin and thick span sets, integer and fractional durations, groups that earn a curve or not."""
    out: list[HazardCase] = []
    for seed in range(40):
        rng = random.Random(1000 + seed)
        n = rng.choice([0, 1, 5, 39, 40, 60, 120, 250])
        whole = rng.random() < 0.5
        p_event = rng.choice([0.05, 0.2, 0.4])
        spans = []
        for _ in range(n):
            group = rng.choice([None, "a", "b", "c"])
            # group "a" ends early more often, so a curve has something to discriminate
            d = rng.expovariate(0.15 if group == "a" else 0.07)
            spans.append(
                {
                    "duration": float(int(d)) if whole else round(d, 3),
                    "event": rng.random() < (p_event * (1.6 if group == "a" else 1.0)),
                    "group": group,
                }
            )
        t_max = rng.choice([None, None, 12.0, 30.0])
        out.append((spans, rng.choice([1, 4, 8, 12]), t_max))
    return out


def concordance_cases() -> list[tuple[list[dict[str, Any]], list[dict[str, Any]], int]]:
    """(fit spans, held-out spans, n_buckets), held-out durations all distinct."""
    out = []
    for seed in range(30):
        rng = random.Random(2000 + seed)

        def spans(n: int, rng: random.Random = rng) -> list[dict[str, Any]]:
            got = []
            for i in range(n):
                group = rng.choice(["a", "b", None])
                d = rng.expovariate(0.2 if group == "a" else 0.08) + i * 1e-6  # distinct times
                got.append({"duration": round(d, 6), "event": rng.random() < 0.45, "group": group})
            return got

        out.append((spans(rng.choice([80, 150, 300])), spans(rng.choice([2, 10, 40, 90])), rng.choice([4, 8])))
    return out


def shrink_cases() -> list[list[dict[str, Any]]]:
    """Strata of units with groups (some None), thin and thick units, dispersed and flat rates."""
    out = []
    for seed in range(25):
        rng = random.Random(3000 + seed)
        rows = []
        for stratum in range(rng.choice([1, 2, 4])):
            base = rng.uniform(0.2, 0.7)
            spread = rng.choice([0.0, 0.02, 0.1])
            mu = rng.uniform(-0.002, 0.002)
            for unit in range(rng.choice([2, 3, 12, 40])):
                n = rng.choice([1, 3, 10, 19, 20, 60, 400])
                p = min(0.99, max(0.01, base + rng.uniform(-spread, spread)))
                k = sum(1 for _ in range(n) if rng.random() < p)
                xs = [rng.gauss(mu + rng.uniform(-spread, spread) / 50, 0.01) for _ in range(n)]
                rows.append(
                    {
                        "stratum": f"s{stratum}",
                        "unit": f"u{unit}",
                        "group": rng.choice([None, "g1", "g2", "g3"]),
                        "n": n,
                        "k": k,
                        "s1": sum(xs),
                        "s2": sum(x * x for x in xs),
                    }
                )
        out.append(rows)
    return out
