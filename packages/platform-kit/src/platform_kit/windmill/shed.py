"""The ONE retry a Windmill step that posts to a shed prefix declares, so a planned maintenance is waited out.

A service under planned maintenance answers its run prefix with 503 and a body whose `status` is
`SHED_STATUS` (`platform_kit.service.shed` is that middleware). Windmill never stops, so a firing
meets the shed; without a retry that outlasts the window, the run records a skip and its work is
simply not done. Short step retries (two tries 30s apart) are over in a minute.

THE POLICY, Windmill-native (a step's `retry`, Windmill's `Retry`): `exponential {attempts: 5,
multiplier: 30, seconds: 2}` waits 60, 120, 240, 480 and 960s, 31 minutes in all. `retry_if` gates
EVERY retry on the failure result, so it retries only:

- the shed body (`SHED_STATUS` in the step's error: the step must keep the response body);
- the STEP's own `ConnectError` (`"name":"ConnectError"`, the error Windmill records for the python
  step itself): the request was never sent, so a re-run is not a second run. NOT the word anywhere:
  a 503 whose body quotes a dependency's ConnectError came from a route that may already have done
  work, and the step records it under another name.

Nothing else retries: a 409 fence, a 500, a 4xx, or a timeout fails on the first try and pages, as
a breakage should.

`delays_s` is Windmill's own delay arithmetic over any declared retry, so a lint can refuse a step
whose window is shorter than the shed it must outlast, or whose single wait is an exponent misread
as a linear step (`MAX_SANE_DELAY_S`). Whether a schedule needs `no_flow_overlap` under this retry
is a cron question: `platform_kit.windmill.cron`.

Stdlib only: importing this needs no extra.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The `status` a shed answer carries; the retry gate and the middleware share this one word.
SHED_STATUS = "degraded_planned"
SHED_RETRY_IF = f'/{SHED_STATUS}|"name":"ConnectError"/.test(JSON.stringify(result))'
#: No `random_factor` key: the stanza spells what the SERVER stores. Windmill marks
#: `ExponentialDelay.random_factor` skip-if-none, so a stanza that kept `random_factor: null`
#: re-drifts on every push. Absent = no jitter.
SHED_RETRY: dict[str, Any] = {
    "exponential": {"attempts": 5, "multiplier": 30, "seconds": 2},
    "retry_if": {"expr": SHED_RETRY_IF},
}
#: The longest a planned maintenance sheds for, which the policy must outlast. A deployment with a
#: longer window passes its own figure to whatever checks `window_s(...) > max_shed_s`.
SHED_MAX_S = 1200
#: Windmill caps each delay at 6h (`MAX_RETRY_INTERVAL`).
WINDMILL_MAX_DELAY_S = 6 * 3600
#: A single wait past an hour is the multiplier-6 / seconds-50 shape (300s, then 4.2h, then the 6h
#: cap): an exponent read as a linear step.
MAX_SANE_DELAY_S = 3600


def delays_s(retry: Mapping[str, Any] | None) -> list[float]:
    """Each wait, in order, as Windmill computes it: constant attempts first, then
    `multiplier * seconds ** n` with n counting EVERY earlier attempt from 1, each capped at 6h.
    Jitter (`random_factor`) is taken at its LOW end, so a window is never overstated; an absent
    field adds no wait, so the window is understated, never overstated."""
    r = retry or {}
    c, e = r.get("constant") or {}, r.get("exponential") or {}
    out = [float(c.get("seconds") or 0)] * int(c.get("attempts") or 0)
    low = 1 - min(int(e.get("random_factor") or 0), 100) / 100
    mult, base = int(e.get("multiplier") or 0), int(e.get("seconds") or 0)
    for _ in range(int(e.get("attempts") or 0)):
        out.append(min(mult * base ** (len(out) + 1) * low, WINDMILL_MAX_DELAY_S))
    return out


def window_s(retry: Mapping[str, Any] | None) -> float:
    """The total wait a declared retry buys."""
    return sum(delays_s(retry))


SHED_WINDOW_S = window_s(SHED_RETRY)
