"""THE reader of a push-quota policy file: validation, the one decision, the ledger path, the sha256 pin.

A policy file declares a shared push budget once (a daily message quota, a reserve kept for pages
that matter, a per-publisher cap, a night window and three tiers) so that every sender, in every
language, reads the same numbers instead of carrying a copy. A shared CASES file holds literal
inputs and answers; every reader runs them in its own CI, and the cases file pins the policy's bytes
by sha256, so an edit to one copy of the policy without its cases fails.

The policy and its cases are the CONSUMER's data: this module ships neither. It reads the file from
`load(path)`, else `$PLATFORM_KIT_NOTIFY_POLICY`; neither is a ValueError (the CLI's exit 2), never
a default.

STDLIB ONLY. A shell library may evaluate `shell_lines()` under a bare `python3` on a host with no
virtualenv, so this module imports nothing outside the standard library.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from .types import TIERS

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The environment variable naming the policy file when no path is passed.
POLICY_ENV: Final = "PLATFORM_KIT_NOTIFY_POLICY"

_TAB = chr(9)

# A name that becomes a PATH SEGMENT is one segment, so a policy edit cannot aim the ledger outside
# the state dir (`"ledger_dir": "../../../home/someone"`): validation here is the only thing standing
# between a hand-edited JSON value and a write path.
_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")
_PUBLISHER = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")
_DIGEST = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+")
_CHARCLASS = re.compile(r"[A-Za-z0-9._/ _-]+")
_TZ = re.compile(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*")
# Appended to the push server's base URL: one absolute path, no '..', no '//', no query, no host.
_URL_PATH = re.compile(r"/[A-Za-z0-9/_.-]+")
# The bounds the strictest reader of the format enforces: no count may exceed one UTC day of the
# anonymous public-server quota (250), and a publisher name is one NTFS path segment (255).
_MAX_COUNT, _MAX_NAME_LEN = 250, 255
_FLAGS = ("pushes", "capped", "reserve", "night_gate")

# decide() answers: the same words every reader uses.
PUSH: Final = "push"
DIGEST: Final = "digest"
HOLD_CAP: Final = "hold_cap"
DEFER_NIGHT: Final = "defer_night"
HOLD_RESERVE: Final = "hold_reserve"


@dataclass(frozen=True)
class TierRule:
    """One tier's flags: does it push at all, is it capped, does the reserve hold it, does night defer it."""

    pushes: bool
    capped: bool
    reserve: bool
    night_gate: bool
    cooldown_s: int


@dataclass(frozen=True)
class NtfyPolicy:
    """A validated policy (`parse()` / `load()`). Every name in it is safe to use as a path segment."""

    daily_messages: int
    reserve: int
    cap: int
    cap_exempt: frozenset[str]
    reserve_exempt: frozenset[str]
    night_tz: str
    night_start: int
    night_end: int
    tiers: dict[str, TierRule]
    ledger_dir: str
    deferred_dir: str
    undelivered_dir: str
    digest_file: str
    safe_chars: str
    max_len: int
    account_path: str

    def in_night(self, local_hour: int) -> bool:
        """[start, end) in the policy's zone, wrapping midnight -- the same expression every reader
        of the format uses. They all assume the window wraps, so parse() refuses one that does not
        rather than this reader answering differently from the others."""
        return local_hour >= self.night_start or local_hour < self.night_end

    def night_hours(self) -> frozenset[int]:
        """The hours (0-23, in `night_tz`) the night window covers."""
        return frozenset(h for h in range(24) if self.in_night(h))

    def decide(  # noqa: PLR0917 - the shared cases' argument order, which every reader follows
        self,
        tier: str,
        publisher: str,
        sent_today: int,
        remaining: int | None,
        et_hour: int,
        can_defer: bool,
        has_sink: bool,
    ) -> str:
        """The one decision: cap -> night defer -> reserve -> push.

        `et_hour` is the hour (0-23) in the policy's `night_tz` (the name is the cases file's key).
        `remaining` None = the quota probe was BLIND, and blind fails open. A hold needs somewhere to
        land (`has_sink`); with nowhere it pushes -- a lost page is worse than a noisy one.
        """
        rule = self.tiers.get(tier, self.tiers["p2"])
        if not rule.pushes:
            return DIGEST if has_sink else PUSH
        if rule.capped and publisher not in self.cap_exempt and sent_today >= self.cap and has_sink:
            return HOLD_CAP
        if rule.night_gate and can_defer and self.in_night(et_hour):
            return DEFER_NIGHT
        if (
            rule.reserve
            and publisher not in self.reserve_exempt
            and remaining is not None
            and remaining <= self.reserve
            and has_sink
        ):
            return HOLD_RESERVE
        return PUSH

    def wants_probe(self, tier: str, publisher: str, has_sink: bool) -> bool:
        """Whether the quota probe could change decide()'s answer for this push."""
        rule = self.tiers.get(tier, self.tiers["p2"])
        return rule.reserve and has_sink and publisher not in self.reserve_exempt

    def replay_budget(self, remaining: int | None, cap: int) -> int:
        """What a spool replay may spend: what lies above the reserve, at most `cap`."""
        if remaining is None:
            return cap
        return max(0, min(cap, remaining - self.reserve))

    def safe_publisher(self, publisher: str) -> str:
        """The publisher as a ledger file name: unsafe characters become `_`, cut at `max_len`."""
        return re.sub(f"[^{self.safe_chars}]", "_", publisher)[: self.max_len]

    def ledger_rel(self, publisher: str, utc: dt.datetime) -> str:
        """<ledger_dir>/<UTC YYYYMMDD>/<safe publisher>: the quota's own day is UTC."""
        day = utc.astimezone(dt.UTC).strftime("%Y%m%d")
        return f"{self.ledger_dir}/{day}/{self.safe_publisher(publisher)}"

    def sent_today(self, state_dir: Path | str, utc: dt.datetime) -> dict[str, int] | None:
        """{publisher file: accepted pushes} for `utc`'s UTC day, read from the send ledger under
        `state_dir` (one non-blank line per accepted push, the layout every sender writes).

        {} = the day dir does not exist: nothing was sent yet. None = the ledger could not be read --
        BLIND IS NOT ZERO, so a caller renders unknown and never "0 sent" over an unreadable dir.
        """
        day = Path(state_dir) / self.ledger_dir / utc.astimezone(dt.UTC).strftime("%Y%m%d")
        try:
            if not day.exists():
                return {}
            out = {}
            for f in day.iterdir():
                with f.open(encoding="ascii", errors="replace") as fh:
                    out[f.name] = sum(1 for ln in fh if ln.strip())
            return out
        except OSError:
            return None


def _name(value: object, pat: re.Pattern[str], what: str) -> str:
    if not isinstance(value, str) or not pat.fullmatch(value) or ".." in value:
        raise ValueError(f"{what}: unsafe or empty name {value!r}")
    return value


def _url_path(value: object, what: str) -> str:
    if not isinstance(value, str) or not _URL_PATH.fullmatch(value) or ".." in value or "//" in value:
        raise ValueError(f"{what}: not a safe absolute path {value!r}")
    return value


def _int(value: object, what: str, lo: int = 0, hi: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < lo or (hi is not None and value > hi):
        raise ValueError(f"{what} is not an int in range")
    return value


def parse(raw: Mapping[str, Any], *, strict_night: bool = False) -> NtfyPolicy:
    """The policy, validated. Raises ValueError (or KeyError) naming what is wrong.

    The UNION of every reader's refusals: `quota.account_path` is a safe URL path, reserve and cap
    are at most one day's quota, a publisher name fits one path segment, every name that becomes a
    path is one segment. `strict_night=True` is the 0..23 night bound of a reader that does not
    accept 24; the default keeps 24 legal (see below), so a caller that wants to know "a 0..23
    reader would refuse this" asks for it.
    """
    if raw.get("schema") != 1:
        raise ValueError(f"schema {raw.get('schema')!r}, this reader knows 1")
    q, cap, night, lay = raw["quota"], raw["publisher_cap"], raw["night"], raw["layout"]
    tiers = {}
    for t in TIERS:
        r = raw["tiers"][t]
        if not all(isinstance(r[f], bool) for f in _FLAGS):
            raise ValueError(f"tiers.{t}: a flag is not a bool")
        tiers[t] = TierRule(
            pushes=r["pushes"],
            capped=r["capped"],
            reserve=r["reserve"],
            night_gate=r["night_gate"],
            cooldown_s=_int(r["cooldown_s"], f"tiers.{t}.cooldown_s"),
        )
    # 24 is allowed on purpose: start 24 / end 0 is "never night" (h >= 24 or h < 0 is never true).
    # A reader that accepts 0..23 only must move in the same release as a policy that ships 24.
    top = 23 if strict_night else 24
    start, end = (
        _int(night["start_hour"], "night.start_hour", 0, top),
        _int(night["end_hour"], "night.end_hour", 0, top),
    )
    if start <= end:
        raise ValueError(f"night window {start}..{end} does not wrap midnight; every reader assumes it does")
    return NtfyPolicy(
        daily_messages=_int(q["daily_messages"], "quota.daily_messages"),
        reserve=_int(q["reserve"], "quota.reserve", 0, _MAX_COUNT),
        cap=_int(cap["per_utc_day"], "publisher_cap.per_utc_day", 1, _MAX_COUNT),
        cap_exempt=frozenset(_name(p, _PUBLISHER, "publisher") for p in cap["exempt"]),
        reserve_exempt=frozenset(_name(p, _PUBLISHER, "publisher") for p in q["reserve_exempt"]),
        night_tz=_name(night["tz"], _TZ, "night.tz"),
        night_start=start,
        night_end=end,
        tiers=tiers,
        ledger_dir=_name(lay["ledger_dir"], _SEGMENT, "layout.ledger_dir"),
        deferred_dir=_name(lay["deferred_dir"], _SEGMENT, "layout.deferred_dir"),
        undelivered_dir=_name(lay["undelivered_dir"], _SEGMENT, "layout.undelivered_dir"),
        digest_file=_name(lay["digest_file"], _DIGEST, "layout.digest_file (<dir>/<file>)"),
        safe_chars=_name(lay["publisher_safe_chars"], _CHARCLASS, "layout.publisher_safe_chars"),
        max_len=_int(lay["publisher_max_len"], "layout.publisher_max_len", 1, _MAX_NAME_LEN),
        account_path=_url_path(q["account_path"], "quota.account_path"),
    )


def policy_path(path: Path | str | None = None) -> Path:
    """The policy file: PATH, else `$PLATFORM_KIT_NOTIFY_POLICY`. Neither = ValueError naming both."""
    p = path or os.environ.get(POLICY_ENV)
    if not p:
        raise ValueError(f"no notify policy configured: pass a policy file (load(path) / the CLI) or set {POLICY_ENV}")
    return Path(p)


def load(path: Path | str | None = None) -> NtfyPolicy:
    """Read and validate the policy file (`policy_path()` resolves which one)."""
    return parse(json.loads(policy_path(path).read_text(encoding="utf-8")))


def sha256_lf(path: Path | str) -> str:
    """sha256 of the file with CRLF folded to LF: a Windows checkout must hash like Linux."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def check_pin(policy: Path | str, cases: Path | str) -> str | None:
    """None when the cases file pins this policy's bytes (`policy_sha256`); else the finding."""
    policy, cases = Path(policy), Path(cases)
    want = json.loads(cases.read_text(encoding="utf-8")).get("policy_sha256")
    got = sha256_lf(policy)
    if want != got:
        return (
            f"{policy.name} sha256 {got} but {cases.name} pins {want}: the policy was edited "
            "without its cases (or this copy drifted from the released one)"
        )
    return None


def shell_lines(p: NtfyPolicy) -> list[str]:
    """`_ENP_<NAME>='<value>'` lines for a shell library to eval. Every value passed parse(), so none
    can carry a quote."""
    out: dict[str, object] = {
        "RESERVE": p.reserve,
        "CAP": p.cap,
        "CAP_EXEMPT": " " + " ".join(sorted(p.cap_exempt)) + " ",
        "RESERVE_EXEMPT": " " + " ".join(sorted(p.reserve_exempt)) + " ",
        "NIGHT_START": p.night_start,
        "NIGHT_END": p.night_end,
        "NIGHT_TZ": p.night_tz,
        "LEDGER_DIR": p.ledger_dir,
        "SAFE_CHARS": p.safe_chars,
        "MAX_LEN": p.max_len,
        "DEFERRED_DIR": p.deferred_dir,
        "UNDELIVERED_DIR": p.undelivered_dir,
        "DIGEST_FILE": p.digest_file,
    }
    for t, rule in p.tiers.items():
        for flag in _FLAGS:
            out[f"{t.upper()}_{flag.upper()}"] = 1 if getattr(rule, flag) else 0
        out[f"{t.upper()}_COOLDOWN"] = rule.cooldown_s
    return [f"_ENP_{k}='{v}'" for k, v in out.items()]


#: The cases file's sections and, per section, the input keys in argument order.
CASE_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "decide": ("tier", "publisher", "sent_today", "remaining", "et_hour", "can_defer", "has_sink"),
    "ledger_path": ("publisher", "utc"),
    "replay_budget": ("remaining", "cap"),
}


def _cell(v: object) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def case_rows(cases: Mapping[str, Any]) -> list[str]:
    """The shared cases flattened for a shell test: `<fn>\\t<why>\\t<in...>\\t<out>`, null -> empty."""
    out = []
    for fn, keys in CASE_KEYS.items():
        for c in cases.get(fn, []):
            out.append(_TAB.join([fn, c["why"], *(_cell(c["in"][k]) for k in keys), _cell(c["out"])]))
    return out


def run_case(p: NtfyPolicy, fn: str, case: Mapping[str, Any]) -> object:
    """One shared case through THIS reader -- what every consumer's CI does in its own language."""
    i = case["in"]
    if fn == "decide":
        return p.decide(*(i[k] for k in CASE_KEYS["decide"]))
    if fn == "ledger_path":
        return p.ledger_rel(i["publisher"], dt.datetime.fromisoformat(i["utc"]))
    if fn == "replay_budget":
        return p.replay_budget(i["remaining"], i["cap"])
    raise ValueError(f"unknown case section {fn!r}")


def case_failures(p: NtfyPolicy, cases: Mapping[str, Any]) -> list[str]:
    """`<fn>: <why>` for every shared case this policy answers differently. Empty = all hold."""
    return [f"{fn}: {c['why']}" for fn in CASE_KEYS for c in cases.get(fn, []) if run_case(p, fn, c) != c["out"]]
