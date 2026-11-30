"""probes -- a pack's absence detectors, contributed as data (content 1.9).

A content pack knows where its own pipeline goes quiet: an item the extractor gave up on, a claim
batch that stopped landing, an entity axis that resolves nothing. Before this kind, a pack's
watchdog lived in the HOST's registry, written in the host's code, so the pack carried a promise
("this fails loudly") that only the host could keep, and a second pack had nowhere to put its own.

A pack contributes each detector as kind `content_probe`: a `platform_kit.watch.spec.WatchdogSpec`
whose `id` is the contribution's key in the pack's manifest (`provides.content_probe`). The
contract adds no new type: the watchdog contract already IS the declaration (status vocabulary,
p2/p3 only, observe-only, `watches` refs), and a second spelling of it would drift from the
runner that evaluates it.

What the contract checks (`probe_errors`): the spec's `kind` is `content_probe` (1.10: the field
the pack loader keys a contribution by; a host's own spec keeps `watchdog`), the id is a kebab-case
slug, the description is a sentence, the probe is callable (a contributed spec with no probe is a
guard that cannot fire).
What it does NOT check, because the names are the host's: the owner and the `watches` kinds
(`platform_kit.watch.spec.WatchVocab`), held by the host's `WatchRegistry` when it registers the
contribution; one id from two packs is the pack loader's refusal (one key, two providers); a
pack id equal to one of the host's own watchdog ids is the host registry's duplicate-id refusal.

The host joins every contribution into its one watch registry, so the runner, the dedup memory
(`platform_kit.watch.state`) and the pager treat a pack's detector exactly as its own; the core
content API serves each one's last reading back by id (`GET {prefix}/probes`, `api.ProbeRead`:
name = the spec id, owner = the contributing pack, verdict = the stored `Status`).

Pure: no SQL, no clock, no I/O.
"""

from __future__ import annotations

import re

from platform_kit.watch.spec import Probe, Status, WatchdogSpec

__all__ = ["PROBE", "Probe", "Status", "WatchdogSpec", "probe_errors"]

#: the contribution kind
PROBE = "content_probe"

_ID_RX = re.compile(r"^[a-z][a-z0-9-]{2,60}$")


def probe_errors(spec: WatchdogSpec) -> list[str]:
    """Why `spec` cannot be a contributed probe; empty when it can. The owner and `watches` kinds
    are the host's vocabulary and are held by its registry, not here."""
    errors: list[str] = []
    if spec.kind != PROBE:
        errors.append(f"kind {spec.kind!r} is not {PROBE!r} (the pack loader keys it by kind; set kind={PROBE!r})")
    if not _ID_RX.match(spec.id):
        errors.append(f"id {spec.id!r} is not a kebab-case slug (3-61 chars, [a-z0-9-], a letter first)")
    if not isinstance(spec.description, str) or not spec.description.strip():
        errors.append("has no description (what absence it detects, one sentence)")
    if not callable(spec.probe):
        errors.append("has no callable probe (a contributed spec that cannot evaluate is a guard that cannot fire)")
    return errors
