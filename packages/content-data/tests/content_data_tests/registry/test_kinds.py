"""The built-in kinds' offline normalizers over SYNTHETIC recorded input: the gmail kinds run the
ingest's own shaping (the lazy import of the Google stack), the others land a written row."""

from __future__ import annotations

import base64
import datetime as dt

import pytest

from content_data.registry import kinds


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _message(*, body: str | None) -> dict[str, object]:
    part = {"mimeType": "text/plain", "body": {"data": _b64(body)}} if body is not None else None
    return {
        "id": "msg-synthetic-0001",
        "threadId": "thread-synthetic-0001",
        "labelIds": ["Label_1001"],
        "internalDate": "1700000000000",
        "snippet": "a synthetic snippet",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": "Subject", "value": "synthetic"}],
            "parts": [part] if part else [],
        },
    }


def test_a_recorded_gmail_message_normalizes_through_the_ingest_shaping() -> None:
    item = kinds.normalize_gmail(_message(body="the synthetic body"), source_id="mail", data_class="public")
    assert item.id == "msg-synthetic-0001"
    assert item.kind == "mail" and item.uses == ("mail",)
    assert item.as_of == dt.datetime(2023, 11, 14, 22, 13, 20, tzinfo=dt.UTC)
    assert item.body == "the synthetic body"


def test_a_message_with_no_text_part_falls_back_to_its_snippet() -> None:
    item = kinds.normalize_gmail(_message(body=None), source_id="mail", data_class="public")
    assert item.body == "a synthetic snippet"


def test_a_landed_row_normalizes_and_a_row_without_an_id_is_refused() -> None:
    item = kinds.normalize_record(
        {"id": 7, "as_of": "2024-01-02T03:04:05+00:00", "body": "b"}, source_id="feed", data_class="public"
    )
    assert item.id == "7" and item.body == "b"
    assert item.as_of == dt.datetime(2024, 1, 2, 3, 4, 5, tzinfo=dt.UTC)
    assert kinds.normalize_record({"id": "x", "as_of": ""}, source_id="feed", data_class="public").as_of is None
    with pytest.raises(KeyError):
        kinds.normalize_record({"body": "b"}, source_id="feed", data_class="public")
