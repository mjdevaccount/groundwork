"""Email domain types.

A minimal projection of one stored email row. `body_html` stays empty unless a use case
actually needs it, which keeps memory predictable.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field

#: What `Email.primary_label` answers when no label id maps to a known class.
OTHER = "other"


@dataclass(frozen=True, slots=True)
class Email:
    msg_id: str
    thread_id: str | None
    label_ids: tuple[str, ...]
    sender: str
    to_addr: str
    subject: str
    received_at: dt.datetime
    snippet: str = ""
    body_text: str = ""
    body_html: str = ""
    attachment_names: tuple[str, ...] = field(default_factory=tuple)
    classification: str | None = None

    def primary_label(self, label_map: Mapping[str, str]) -> str:
        """Resolve the first known label in `label_ids` order, else `OTHER`.

        `label_map` maps Gmail label ids to the classes the deployment cares about; the host
        injects it. A label mapped to `OTHER` is skipped, so a more specific one can still win.
        """
        for lid in self.label_ids:
            cls = label_map.get(lid)
            if cls is not None and cls != OTHER:
                return cls
        return OTHER


__all__ = ["OTHER", "Email"]
