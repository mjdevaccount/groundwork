"""publishers -- who a content pack publishes AS, declared as data (content 1.8).

One pack can carry several publishers, and two packs can each carry their own: a publisher is
configuration, not code. It binds, per publisher, what the earlier kinds carry loose:

    Publisher(name, voice_prefix, prompt_root, prompt_overrides, branding, source_binding=None)
        name              the contribution's key (`provides.content_publisher`), a slug
        voice_prefix      the one prefix its voices live under (`claims.voice_id`); a claim
                          producer of this publisher writes under it, and a reader maps a voice
                          back to its publisher with `owner_of`
        prompt_root       the NAME of a `content_prompt_packs` contribution: the prompts it runs
        prompt_overrides  prompt pack id -> the pack id that replaces it for this publisher; both
                          must be packs the root ships
        branding          display strings only (a label, a short name, a colour token): what a
                          host's reads and panels show; never logic
        source_binding    the `content_source_kind` its items come from, or None (filled when
                          ingest adopts the contract)

`check` holds each contribution to `publisher_errors` and its key's name, then the set of them to
`publisher_errors_across`: a `prompt_root` that names no prompt-pack contribution, an override id
the root does not ship, a voice prefix that collides with another publisher's (equal, or one a
dotted prefix of the other, so `owner_of` could not tell them apart), and a source binding to an
undeclared source kind are each a refusal at boot, never a warning.

Pure: no I/O beyond the `pack.yaml` existence test the prompt-pack check already makes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from content_data.claims import valid_prefix

__all__ = ["PUBLISHER", "Publisher", "owner_of", "publisher_errors", "publisher_errors_across"]

#: the contribution kind
PUBLISHER = "content_publisher"

_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,59}$")


@dataclass(frozen=True)
class Publisher:
    """One publisher a pack declares (see the module docstring)."""

    name: str
    voice_prefix: str
    prompt_root: str
    prompt_overrides: Mapping[str, str]
    branding: Mapping[str, str]
    source_binding: str | None = None
    kind: str = PUBLISHER


def _str_map_errors(what: str, m: object) -> list[str]:
    if not isinstance(m, Mapping):
        return [f"{what} is not a mapping"]
    return [f"{what} {k!r}: {v!r} is not a non-empty string pair" for k, v in m.items()
            if not (isinstance(k, str) and k and isinstance(v, str) and v)]  # fmt: skip


def publisher_errors(p: Publisher) -> list[str]:
    """Every way `p` breaks the kind on its own; empty when it holds."""
    errors: list[str] = []
    if not (isinstance(p.name, str) and _NAME.match(p.name)):
        errors.append(f"name {p.name!r} is not a slug")
    if not (isinstance(p.voice_prefix, str) and valid_prefix(p.voice_prefix)):
        errors.append(f"voice_prefix {p.voice_prefix!r} is not dot-separated [a-z0-9-] slugs")
    if not (isinstance(p.prompt_root, str) and p.prompt_root):
        errors.append(f"prompt_root {p.prompt_root!r} does not name a prompt-pack contribution")
    errors += _str_map_errors("prompt_overrides", p.prompt_overrides)
    errors += _str_map_errors("branding", p.branding)
    if p.source_binding is not None and not (isinstance(p.source_binding, str) and p.source_binding):
        errors.append(f"source_binding {p.source_binding!r} does not name a source kind")
    return errors


def _collide(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def publisher_errors_across(
    publishers: Iterable[Publisher], prompt_roots: Mapping[str, Path | str], source_kinds: Iterable[str]
) -> list[str]:
    """The set of publishers held to the other contributions: `prompt_roots` is prompt-pack
    contribution name -> its root, `source_kinds` the declared source kind names. Empty when every
    reference resolves and no two voice prefixes collide."""
    held = sorted(publishers, key=lambda p: p.name)
    sources = set(source_kinds)
    errors: list[str] = []
    for p in held:
        root = prompt_roots.get(p.prompt_root)
        if root is None:
            errors.append(f"publisher {p.name!r}: prompt_root {p.prompt_root!r} is no prompt-pack contribution")
        else:
            errors += [f"publisher {p.name!r}: prompt_overrides names pack {pid!r}, which {p.prompt_root!r} "
                       "does not ship" for pid in sorted({*p.prompt_overrides, *p.prompt_overrides.values()})
                       if not (Path(root) / pid / "pack.yaml").is_file()]  # fmt: skip
        if p.source_binding is not None and p.source_binding not in sources:
            errors.append(f"publisher {p.name!r}: source_binding {p.source_binding!r} is no declared source kind")
    for i, a in enumerate(held):
        for b in held[i + 1 :]:
            if _collide(a.voice_prefix, b.voice_prefix):
                errors.append(
                    f"publishers {a.name!r} and {b.name!r}: voice prefixes {a.voice_prefix!r} and "
                    f"{b.voice_prefix!r} collide"
                )
    return errors


def owner_of(publishers: Mapping[str, object] | Iterable[Publisher], voice: str) -> Publisher | None:
    """The publisher whose prefix a voice id lives under (`prefix.` then the rest), or None. Unique
    once `publisher_errors_across` holds: no two prefixes collide."""
    items = publishers.values() if isinstance(publishers, Mapping) else publishers
    for p in items:
        if isinstance(p, Publisher) and voice.startswith(p.voice_prefix + "."):
            return p
    return None
