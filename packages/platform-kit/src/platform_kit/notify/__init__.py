"""The one push path: a `Notice` on a declared `Channel`, through `Notifier.notify`, to a `Delivery`.

    types      Notice / Channel / Dedup / Budget / Outcome / Delivery, TIERS, ClockBlind -- stdlib
    pipeline   Notifier: dedup, budget, publish, record, never raise -- stdlib
    local      LocalLedger: the ledger's rules in process memory, for a ledger outage -- stdlib
    ledger     SqlLedger over the consumer's three tables + `ddl` + `outcome_series` -- extra `[sql]`
               (not imported here)
    policy     NtfyPolicy: THE reader of a push-quota policy file (validation, decide(), the ledger
               path, the sha256 pin, shell lines) -- stdlib
    publishers Sender: the declared sender registry, checked against the policy -- stdlib
    alertmanager  am_night_findings: Alertmanager's night mute vs the policy's night -- extra
               `[alertmanager]` (PyYAML, imported only when a file is judged; not imported here)
    spool      the spool file contract (night, undelivered, digest, send ledger) + header_safe -- stdlib
    ntfy       NtfyTransport: the Transport over an ntfy server -- extra `[http]` (not imported here)
    cli        `platform-kit-notify` / `python -m platform_kit.notify.cli` -- stdlib

The transport (who actually sends), the policy file, the sender registry and the table names are
the consumer's: the package ships none of them.
"""

from .local import LocalLedger
from .pipeline import Ledger, Notifier, Transport, default_tier_for
from .policy import POLICY_ENV, NtfyPolicy, TierRule
from .publishers import REGISTRY_ENV, Sender
from .types import (
    RECORDED,
    TIERS,
    Budget,
    Channel,
    ClockBlind,
    Dedup,
    Delivery,
    Notice,
    Outcome,
    delivered_for,
    window_key,
)

__all__ = [
    "POLICY_ENV",
    "RECORDED",
    "REGISTRY_ENV",
    "TIERS",
    "Budget",
    "Channel",
    "ClockBlind",
    "Dedup",
    "Delivery",
    "Ledger",
    "LocalLedger",
    "Notice",
    "Notifier",
    "NtfyPolicy",
    "Outcome",
    "Sender",
    "TierRule",
    "Transport",
    "default_tier_for",
    "delivered_for",
    "window_key",
]
