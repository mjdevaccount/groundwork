"""Seeded synthetic series the suites share: an AR(1) path and a clustered score/label tape."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import random


def ar1(rng: random.Random, n: int, phi: float) -> list[float]:
    """Return an AR(1) path of length n with unit-variance Gaussian shocks, drawn from `rng`."""
    x = [rng.gauss(0.0, 1.0)]
    for _ in range(n - 1):
        x.append(phi * x[-1] + rng.gauss(0.0, 1.0))
    return x


def tape(rng: random.Random, n_clusters: int, per: int, signal: float) -> tuple[list[float], list[int], list[int]]:
    """Return (scores, labels, clusters): `per` rows per cluster, positives shifted up by `signal`."""
    p: list[float] = []
    y: list[int] = []
    c: list[int] = []
    for k in range(n_clusters):
        for _ in range(per):
            lab = rng.random() < 0.5
            p.append(rng.gauss(signal if lab else 0.0, 1.0))
            y.append(int(lab))
            c.append(k)
    return p, y, c
