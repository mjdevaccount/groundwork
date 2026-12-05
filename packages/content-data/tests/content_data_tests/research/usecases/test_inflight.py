"""inflight: the live-request registry behind GET /inflight and POST /cancel."""

from __future__ import annotations

import asyncio
import contextlib

from content_data.research.usecases.inflight import PROMPT_CHARS, Inflight


def test_register_keeps_the_last_user_prompt_capped_and_ids_increase():
    reg = Inflight()
    a = reg.register(
        "quick-think-web",
        "192.0.2.1",
        [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "x"},
            {"role": "user", "content": "q" * 1000},
        ],
    )
    b = reg.register("deep-think-web", "192.0.2.2", [])
    assert (a.id, b.id) == (1, 2)
    assert a.prompt == "q" * PROMPT_CHARS and b.prompt == ""


def test_snapshot_is_oldest_first_and_shows_the_ticked_state():
    reg = Inflight()
    a = reg.register("m", "c", [])
    b = reg.register("m", "c", [])
    b.started = a.started - 5
    a.tick("turn 2: calling model", 2)
    snap = reg.snapshot()
    assert [s["id"] for s in snap] == [b.id, a.id]
    assert snap[1]["state"] == "turn 2: calling model" and snap[1]["round"] == 2
    assert set(snap[0]) == {"id", "model", "client", "prompt", "state", "round", "elapsed_s", "cancel"}


def test_unregister_forgets_and_tolerates_unknown_ids():
    reg = Inflight()
    rec = reg.register("m", "c", [])
    reg.unregister(rec.id)
    reg.unregister(999)
    assert reg.snapshot() == []


def test_cancel_flags_the_record_and_cancels_its_task():
    async def go() -> tuple[bool, bool, bool]:
        reg = Inflight()
        rec = reg.register("m", "c", [])
        rec.task = asyncio.create_task(asyncio.sleep(60))
        found = reg.cancel(rec.id)
        with contextlib.suppress(asyncio.CancelledError):
            await rec.task
        return found, rec.cancel, rec.task.cancelled()

    assert asyncio.run(go()) == (True, True, True)


def test_cancel_of_an_unknown_or_missing_id_is_false():
    reg = Inflight()
    assert reg.cancel(None) is False and reg.cancel(7) is False
