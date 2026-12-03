"""What the running process's configuration IS, and the watch for a TUNABLE the deployment sets by env.

`view(domains)` is the body a consumer serves (e.g. as its config route): one entry per domain -- its
fingerprint and every knob's effective value with the layer that supplied it, secrets masked BY
CLASS (never by name) -- plus the roll-ups a config watch and a daily read want:

  * `sources`           -- {source: knob count};
  * `tunables_from_env` -- every TUNABLE whose env value DIFFERS from its code default ("the
    deployment differs from the code here"; a TUNABLE's home is its code default);
    `tunables_overridden` is the same set as {knob, env, value} for `judge_drift`;
  * `tunables_env_default` -- env-set knobs whose value IS the code default: a deployment default
    repeating the code, not drift, so never listed as drift.

Each domain is built FRESH from the process environment on every call: a cached copy would show
the boot's values, not the running ones.

`judge_drift` holds the overridden set against the consumer's DECLARED overrides: OK when every
override is declared (and a pinned one holds its value); WARN naming an UNDECLARED override, a
declared one whose value MOVED, or a STALE declaration the deployment no longer overrides (left in
place, a later re-introduction of that override would arrive silently pre-declared).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any, Protocol

from platform_kit.watch.spec import Probe, Status

from ..knobs import Domain, KnobClass, Source
from ..render import effective, fingerprint


class Declared(Protocol):
    """One declared env override: `expected` is the pinned value (or the consumer's "unpinned" mark),
    `moved(value)` is True when a pinned value is not the live one."""

    @property
    def expected(self) -> Any: ...

    def moved(self, value: Any) -> bool: ...


def view(domains: Sequence[type[Domain]], *, plugins: Any = None) -> dict[str, Any]:
    """Every domain's fingerprint and effective knobs, the source roll-ups, and `plugins` (whatever
    the consumer reports as its loaded plugin set; None when it has none)."""
    out: list[dict[str, Any]] = []
    sources: dict[str, int] = {}
    from_env: list[str] = []
    overridden: list[dict[str, Any]] = []
    repeated: list[str] = []
    for cls in domains:
        d = cls()
        knobs = [asdict(e) for e in effective(d)]
        for e in knobs:
            sources[e["source"]] = sources.get(e["source"], 0) + 1
            if e["cls"] == KnobClass.TUNABLE and e["source"] == Source.ENV:
                label = f"{cls.domain}.{e['name']} ({e['env']})"
                if e["value"] == e["default"]:
                    repeated.append(label)
                    continue
                from_env.append(label)
                overridden.append({"knob": f"{cls.domain}.{e['name']}", "env": e["env"], "value": e["value"]})
        out.append({"domain": cls.domain, "fingerprint": fingerprint(d), "knobs": knobs})
    return {
        "n_domains": len(out),
        "n_knobs": sum(len(d["knobs"]) for d in out),
        "sources": sources,
        "tunables_from_env": from_env,
        "tunables_overridden": overridden,
        "tunables_env_default": repeated,
        "plugins": plugins,
        "domains": out,
    }


def _names(xs: list[str]) -> str:
    return ", ".join(xs[:12]) + (" ..." if len(xs) > 12 else "")


def judge_drift(
    overridden: list[dict[str, Any]],
    declared: Mapping[str, Declared],
    *,
    repeated: int = 0,
    declared_at: str,
    view_at: str,
) -> Probe:
    """`overridden` = `view(...)["tunables_overridden"]`; `declared` = env name -> its declaration;
    `repeated` = env-set knobs equal to the code default (counted, never drift); `declared_at` and
    `view_at` name where the declarations live and where the view is served, in the verdict. Pure.

    WARN on any mismatch between the declared list and the deployment, each named in `subjects` by
    env var: UNDECLARED, MOVED (a pinned value changed), STALE (declared, no longer overridden)."""
    live = {o["env"] for o in overridden}
    bad: dict[str, str] = {}
    for o in overridden:
        d = declared.get(o["env"])
        if d is None:
            bad[o["env"]] = f"UNDECLARED: {o['knob']} ({o['env']}) = {o['value']!r}"
        elif d.moved(o["value"]):
            bad[o["env"]] = f"MOVED: {o['knob']} ({o['env']}) = {o['value']!r}, declared {d.expected!r}"
    for env in sorted(set(declared) - live):
        bad[env] = f"STALE: {env} is declared but the box no longer overrides it (retire the declaration)"
    kinds = {k: sorted(e for e, msg in bad.items() if msg.startswith(k)) for k in ("UNDECLARED", "MOVED", "STALE")}
    n_declared = sum(1 for o in overridden if o["env"] in declared)
    m: dict[str, Any] = {
        "tunables_from_env": len(overridden),
        "declared": n_declared,
        "undeclared": len(kinds["UNDECLARED"]),
        "moved": len(kinds["MOVED"]),
        "stale": len(kinds["STALE"]),
        "env_repeats_default": repeated,
        "stale_declarations": kinds["STALE"],
        "knobs": [o["knob"] for o in overridden],
    }
    tail = f"; {repeated} env var(s) repeat the code default (not drift)"
    if bad:
        parts = [f"{len(v)} {k}: {_names(v)}" for k, v in kinds.items() if v]
        return Probe(
            Status.WARN,
            f"the box and its declared overrides ({declared_at}) disagree: "
            + "; ".join(parts)
            + f"; {n_declared} of {len(overridden)} override(s) declared"
            + tail,
            m,
            subjects=bad,
        )
    return Probe(
        Status.OK, f"{len(overridden)} TUNABLE override(s), all {n_declared} declared" + tail + f" ({view_at})", m
    )


__all__ = ["Declared", "judge_drift", "view"]
