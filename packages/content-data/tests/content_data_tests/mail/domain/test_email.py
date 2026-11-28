"""Domain unit tests: Email.primary_label routing (synthetic label ids)."""

from __future__ import annotations

import datetime as dt

from content_data.mail.domain.email import OTHER, Email

LABEL_MAP: dict[str, str] = {
    "Label_1001": "newsletter",
    "Label_1002": "alerts",
    "Label_1003": OTHER,
}


def _email(*labels: str) -> Email:
    return Email(
        msg_id="m",
        thread_id="t",
        label_ids=tuple(labels),
        sender="x",
        to_addr="y",
        subject="s",
        received_at=dt.datetime(2026, 5, 22, tzinfo=dt.UTC),
    )


def test_primary_label_picks_first_known() -> None:
    e = _email("UNREAD", "Label_1001", "CATEGORY_UPDATES")
    assert e.primary_label(LABEL_MAP) == "newsletter"


def test_primary_label_falls_through_to_other() -> None:
    e = _email("UNREAD", "INBOX")
    assert e.primary_label(LABEL_MAP) == OTHER


def test_primary_label_skips_a_label_mapped_to_other() -> None:
    e = _email("Label_1003", "Label_1002")
    assert e.primary_label(LABEL_MAP) == "alerts"
