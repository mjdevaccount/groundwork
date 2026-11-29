"""dlt source: Gmail via Google Gmail API.

Pulls messages from a configurable list of Gmail labels and lands them in the dlt dataset
`run(dataset_name=)` names (default `DATASET_NAME`), table `emails`. One row per msg_id;
labels are stored as a JSON array. The labels are configured per deployment by *id* (never a
hard-coded label-name to label-id mapping).

Auth: OAuth 2.0 refresh-token flow. The owner runs an offline OAuth
dance once and produces a `token.json` (the refresh token file). The
source loads it via env var GMAIL_TOKEN_PATH and refreshes the access
token on the fly via google-auth's `Credentials.from_authorized_user_file`.

Incremental: `internal_date` (Unix ms) — dlt persists the high-water
mark per-label.

The dlt DESTINATION is the caller's argument, and what a run learns (a skipped message, a
degraded fetch) is reported through `content_data.observe`, so this module imports nothing of the
host. A host's runnable wrapper supplies the destination, its logging and its CLI:

    GMAIL_TOKEN_PATH=./secrets/gmail-token.json GMAIL_LABEL_IDS=Label_123,Label_456 \
        python -c "from content_data.mail.sources import gmail; gmail.run(destination=...)"
"""

from __future__ import annotations

import base64
import datetime as dt
import os
import time
from collections.abc import Iterable, Iterator
from typing import Any

import dlt
from google.auth.exceptions import TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from content_data import observe
from content_data.mail.sources.gmail_fetch import FetchStats, call_with_retry, fetch_message

PIPELINE_NAME = "gmail"
DATASET_NAME = "raw_gmail"
SCOPES = ("https://www.googleapis.com/auth/gmail.readonly",)


REFRESH_ATTEMPTS = 3
REFRESH_BACKOFF_S = 1.0  # doubling: 1s, 2s


def _refresh_with_retry(creds: Credentials, sleep: Any = time.sleep) -> None:
    """Refresh the access token, retrying only on TRANSPORT failures.

    WHY. A frequent ingest refreshes the token against Google's OAuth endpoint on every run, and
    a container's DNS can fail a single lookup (`NameResolutionError ... Temporary failure in name
    resolution`). A single unretried attempt turns that one lookup into a whole failed ingest.

    TRANSPORT ONLY, deliberately. `RefreshError` is a sibling class, not a subclass, and it
    means the refresh token itself is rejected -- revoked, expired, or wrong. Retrying that
    cannot help and would hammer Google's endpoint with a credential it has already refused
    three times as fast as the loop allows. Catching the base `GoogleAuthError` here would
    quietly do exactly that, so the narrow class is the point rather than an oversight.
    """
    retrying = Retrying(
        stop=stop_after_attempt(REFRESH_ATTEMPTS),
        wait=wait_exponential(multiplier=REFRESH_BACKOFF_S),  # 1s, 2s; none after the last
        retry=retry_if_exception_type(TransportError),
        sleep=sleep,
    )
    try:
        retrying(creds.refresh, Request())
    except RetryError as exc:
        last = exc.last_attempt.exception()
        raise RuntimeError(
            f"gmail token refresh failed after {REFRESH_ATTEMPTS} transport attempts: {last}",
        ) from last


def _gmail_service(token_path: str) -> Any:
    """Build a Gmail API client with auto-refreshing credentials."""
    creds = Credentials.from_authorized_user_file(token_path, list(SCOPES))  # type: ignore[no-untyped-call]
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            _refresh_with_retry(creds)
        else:
            raise RuntimeError(
                f"gmail token at {token_path} is invalid and has no refresh_token",
            )
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def env_token_path() -> str:
    """GMAIL_TOKEN_PATH, the one environment read every Gmail puller shares: a new puller reads it
    through here."""
    return os.environ["GMAIL_TOKEN_PATH"]


def _list_ids(
    service: Any,
    label_id: str | None,
    *,
    max_results: int,
    query: str | None,
    stats: FetchStats | None = None,
) -> Iterator[str]:
    """Yield message IDs for one label (or, with label_id None, for the query alone), page by page.
    A page fetch gets the same bounded network retry as a message; a refused page fails the run."""
    kwargs: dict[str, Any] = {"userId": "me", "maxResults": max_results, "q": query or ""}
    if label_id:
        kwargs["labelIds"] = [label_id]
    req = service.users().messages().list(**kwargs)
    while req is not None:
        resp = call_with_retry(req.execute, what=f"messages.list {label_id}", stats=stats)
        for m in resp.get("messages", []) or []:
            yield m["id"]
        req = service.users().messages().list_next(req, resp)


def _b64url_decode(s: str) -> str:
    return base64.urlsafe_b64decode(s.encode("ascii")).decode("utf-8", "replace")


def _walk_body(part: dict[str, Any], want_mime: str) -> str:
    """Return first body chunk matching want_mime, decoded; empty otherwise."""
    if part.get("mimeType") == want_mime:
        data = (part.get("body") or {}).get("data")
        if data:
            return _b64url_decode(data)
    for sub in part.get("parts", []) or []:
        text = _walk_body(sub, want_mime)
        if text:
            return text
    return ""


def _attachment_names(part: dict[str, Any]) -> list[str]:
    names: list[str] = []
    fn = part.get("filename")
    if fn:
        names.append(fn)
    for sub in part.get("parts", []) or []:
        names.extend(_attachment_names(sub))
    return names


def _shape_message(msg: dict[str, Any]) -> dict[str, Any]:
    headers = {
        (h.get("name") or "").lower(): h.get("value") or "" for h in (msg.get("payload") or {}).get("headers", []) or []
    }
    payload = msg.get("payload") or {}
    internal_ms_raw = msg.get("internalDate")
    try:
        internal_ms = int(internal_ms_raw) if internal_ms_raw is not None else None
    except (TypeError, ValueError):
        internal_ms = None
    received_iso: str | None = None
    if internal_ms is not None:
        received_iso = dt.datetime.fromtimestamp(internal_ms / 1000.0, tz=dt.UTC).isoformat()

    return {
        "msg_id": msg["id"],
        "thread_id": msg.get("threadId"),
        "label_ids": list(msg.get("labelIds", []) or []),
        "sender": headers.get("from", ""),
        "to_addr": headers.get("to", ""),
        "subject": headers.get("subject", ""),
        "date_raw": headers.get("date", ""),
        "internal_date_ms": internal_ms,
        "received_at": received_iso,
        "snippet": msg.get("snippet", "") or "",
        "body_text": _walk_body(payload, "text/plain"),
        "body_html": _walk_body(payload, "text/html"),
        "attachment_names": _attachment_names(payload),
        "fetched_at": dt.datetime.now(dt.UTC).isoformat(),
    }


@dlt.resource(
    name="emails",
    write_disposition="merge",
    primary_key="msg_id",
    # Keep label_ids + attachment_names as JSON columns on the parent
    # table; without this dlt normalizes them into child tables
    # (emails__label_ids, emails__attachment_names), which breaks a
    # reader that selects them from the parent row.
    columns={
        "label_ids": {"data_type": "json"},
        "attachment_names": {"data_type": "json"},
    },
)
def emails_resource(
    label_ids: Iterable[str],
    token_path: str = dlt.config.value,
    max_results_per_label: int = 50,
    query: str | None = None,
    max_total: int | None = None,
    stats: FetchStats | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield one row per message across all configured labels.

    Cross-run dedup is owned by dlt's merge + msg_id PK. Within a run,
    `seen` dedups messages tagged with multiple polled labels so the
    full label_ids array on the parent row stays intact. The Gmail
    query (GMAIL_QUERY env) bounds the lookback window.

    A message Gmail refuses (400 failedPrecondition / 404) is SKIPPED and counted in `stats`
    rather than failing the extract: one bad message must not fail a whole cycle.
    Policy and the why: `content_data.mail.sources.gmail_fetch`.
    """
    stats = stats if stats is not None else FetchStats()
    service = _gmail_service(token_path)
    # Dedup across labels in this run; dlt's merge handles cross-run dedup.
    seen: set[str] = set()
    yielded = 0
    for label_id in label_ids:
        for mid in _list_ids(
            service,
            label_id,
            max_results=max_results_per_label,
            query=query,
            stats=stats,
        ):
            if max_total is not None and yielded >= max_total:
                return
            if mid in seen:
                continue
            seen.add(mid)
            full = fetch_message(service, mid, stats)
            if full is None:
                continue  # refused by Gmail: logged + counted in stats, never silent
            row = _shape_message(full)
            yielded += 1
            yield row


@dlt.source(name=PIPELINE_NAME)
def gmail_source(
    label_ids: Iterable[str],
    token_path: str = dlt.config.value,
    max_results_per_label: int = 50,
    query: str | None = None,
    max_total: int | None = None,
    stats: FetchStats | None = None,
) -> Any:
    return emails_resource(
        label_ids=list(label_ids),
        token_path=token_path,
        max_results_per_label=max_results_per_label,
        query=query,
        max_total=max_total,
        stats=stats,
    )


def report_fetch(stats: FetchStats) -> dict[str, Any]:
    """Put this run's fetch stats where they are READ. Any skip is noted on the host's unit of work
    (`content_data.observe.note`); past DEGRADED_SKIP_FRACTION the unit is also marked degraded.
    Outside any unit (a CLI) both are no-ops and the returned summary is the record."""
    summary = stats.summary()
    if stats.skipped:
        observe.note(
            gmail_skipped=summary["skipped"],
            gmail_skipped_ids=summary["skipped_ids"],
            gmail_attempted=summary["attempted"],
        )
    reason = stats.degraded_reason()
    if reason:
        observe.degraded(reason)
    return summary


def beat_fetch_detail(info: Any) -> dict[str, Any]:
    """The fetch keys for a host's ingest heartbeat detail, from `run()`'s return. A skip never
    flips the beat's `ok` -- the run still landed everything else; the degraded verdict past the
    skip fraction is the unit of work's. None (not 0) when `run` reported no stats."""
    fetch = (info.get("fetch") if isinstance(info, dict) else None) or {}
    return {"skipped": fetch.get("skipped"), "fetch_degraded": fetch.get("degraded")}


def run(
    label_ids: list[str] | None = None,
    *,
    destination: Any,
    max_results_per_label: int = 50,
    query: str | None = None,
    dataset_name: str = DATASET_NAME,
) -> dict[str, Any]:
    """One pull into `destination` (a dlt destination: REQUIRED, never a default -- a silent
    default would pick a write disposition the host did not choose, such as a TRUNCATE that takes
    a table lock).

    Env vars honored:
      GMAIL_TOKEN_PATH        path to OAuth refresh-token JSON (required)
      GMAIL_LABEL_IDS         comma-separated label ids (required if label_ids arg is None)
      GMAIL_QUERY             Gmail search query passed to `messages.list`
                              (e.g. `newer_than:7d`). Bound the first ingest.
      GMAIL_MAX_RESULTS       hard cap on rows yielded across all labels.
                              dlt's pagination is unbounded otherwise.
    """
    token_path = env_token_path()
    if label_ids is None:
        raw = os.environ.get("GMAIL_LABEL_IDS", "")
        label_ids = [s.strip() for s in raw.split(",") if s.strip()]
    if not label_ids:
        raise RuntimeError(
            "no gmail label_ids supplied (pass arg or set GMAIL_LABEL_IDS)",
        )
    if query is None:
        query = os.environ.get("GMAIL_QUERY") or None
    max_total_env = os.environ.get("GMAIL_MAX_RESULTS")
    max_total = int(max_total_env) if max_total_env else None

    pipeline = dlt.pipeline(
        pipeline_name=PIPELINE_NAME,
        destination=destination,
        dataset_name=dataset_name,
    )
    stats = FetchStats()
    info = pipeline.run(
        gmail_source(
            label_ids=label_ids,
            token_path=token_path,
            max_results_per_label=max_results_per_label,
            query=query,
            max_total=max_total,
            stats=stats,
        )
    )
    return {
        "pipeline": PIPELINE_NAME,
        "dataset": dataset_name,
        "labels": label_ids,
        "load_info": str(info),
        "fetch": report_fetch(stats),
    }


def list_labels(token_path: str) -> list[dict[str, Any]]:
    """Helper: list all label IDs + names for the authenticated mailbox.

    Run once the OAuth token exists, to find the label ids `run()` takes.
    """
    service = _gmail_service(token_path)
    resp = service.users().labels().list(userId="me").execute()
    return resp.get("labels", []) or []
