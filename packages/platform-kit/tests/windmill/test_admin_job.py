"""windmill.admin_job: one declaration read once (`build`), rendered purely into a flow and its schedules."""

from __future__ import annotations

from typing import Any

import pytest

from platform_kit.windmill import admin_job as aj
from platform_kit.windmill.shed import SHED_RETRY

TARGET = aj.Target(
    service_url="http://svc:8080/api",
    key_variable="u/admin/svc_key",
    handler="u/admin/on_error",
    timezone="Europe/London",
    email="owner@svc.example",
)


def _job(**kw: Any) -> aj.AdminJob:
    return aj.build("probe", {"summary": "p", **kw})[1]


def test_must_fire_a_five_field_cron_is_refused() -> None:
    with pytest.raises(ValueError, match="SECONDS"):
        _job(cron="0 9 * * 1-5")


def test_build_splits_the_spec_from_the_job() -> None:
    spec, job = aj.build("probe", {"summary": "p", "idempotent": True, "note": "n", "cron": "0 0 9 * * *"})
    assert spec == {"idempotent": True, "note": "n"}
    assert job.flow == "u/admin/probe" and job.beats == (aj.Beat(cron="0 0 9 * * *"),)
    beats = (aj.Beat("0 0 9 * * *"), {"cron": "0 0 10 * * *", "path": "x"})
    _, many = aj.build("probe", {"summary": "p", "beats": beats})
    assert [b.cron for b in many.beats] == ["0 0 9 * * *", "0 0 10 * * *"]


@pytest.mark.parametrize(
    ("kw", "err"),
    [
        ({"schedule": "x"}, TypeError),
        ({"cron": "0 0 9 * * *", "beats": ({"cron": "0 0 9 * * *"},)}, TypeError),
        ({"beats": ({"cron": "0 0 9 * * *"}, {"cron": "0 0 10 * * *"})}, ValueError),
        ({"params": {"bad-name": 1}}, ValueError),
        ({"inputs_to": "query"}, ValueError),
        ({"retry": (2, 30)}, TypeError),
    ],
    ids=["unknown", "cron-and-beats", "shared-path", "bad-param", "inputs-to", "retry-kw"],
)
def test_build_refuses_what_it_cannot_render(kw: dict[str, Any], err: type[Exception]) -> None:
    with pytest.raises(err):
        _job(**kw)


@pytest.mark.parametrize("blank", ["service_url", "key_variable", "handler", "timezone", "email", "step"])
def test_a_target_with_a_blank_field_is_refused(blank: str) -> None:
    fields = {
        "service_url": "u",
        "key_variable": "k",
        "handler": "h",
        "timezone": "UTC",
        "email": "e",
        "step": "s",
        blank: " ",
    }
    with pytest.raises(ValueError, match=blank):
        aj.Target(**fields)


def test_render_flow_is_one_step_on_the_target_step_plus_the_failure_module() -> None:
    doc = aj.render_flow(_job(timeout_s=60, step_id="go", description="d"), TARGET)
    (step,) = doc["value"]["modules"]
    assert step["id"] == "go" and step["value"]["path"] == aj.SHARED_STEP
    assert step["summary"] == "POST /admin/run/probe"
    assert step["value"]["input_transforms"] == {
        "service_url": {"type": "static", "value": "http://svc:8080/api"},
        "key_variable": {"type": "static", "value": "u/admin/svc_key"},
        "kind": {"type": "static", "value": "probe"},
        "timeout": {"type": "static", "value": 60.0},
    }
    assert doc["value"]["failure_module"]["value"]["path"] == "u/admin/on_error"
    assert doc["schema"] == {"type": "object", "properties": {}, "required": []}
    assert doc["description"] == "d"
    assert "description" not in aj.render_flow(_job(), TARGET)


def test_every_rendered_step_carries_the_shed_retry_as_its_own_copy() -> None:
    a, b = (aj.render_flow(_job(), TARGET)["value"]["modules"][0] for _ in range(2))
    assert a["retry"] == SHED_RETRY
    a["retry"]["exponential"]["attempts"] = 99
    assert b["retry"] == SHED_RETRY


def test_an_input_default_is_baked_into_the_expr_and_statics_ride_along() -> None:
    job = _job(
        inputs={"name": {"default": "x"}, "day": {}, "n": {"default": 3}, "on": {"default": True}},
        params={"lookback": 5},
        body={},
        route="/ops/admin/run",
    )
    doc = aj.render_flow(job, TARGET)
    it = doc["value"]["modules"][0]["value"]["input_transforms"]
    assert it["params"] == {
        "type": "javascript",
        "expr": '({name: flow_input.name ?? "x", day: flow_input.day, n: flow_input.n ?? 3, '
        "on: flow_input.on ?? true, lookback: 5})",
    }
    assert it["body"] == {"type": "static", "value": {}}
    assert it["route"] == {"type": "static", "value": "/ops/admin/run"}
    props = doc["schema"]["properties"]
    want = {"name": "string", "day": "string", "n": "integer", "on": "boolean"}
    assert {k: v["type"] for k, v in props.items()} == want


def test_static_params_alone_are_a_static_transform() -> None:
    it = aj.render_flow(_job(params={"limit": 3}), TARGET)["value"]["modules"][0]["value"]["input_transforms"]
    assert it["params"] == {"type": "static", "value": {"limit": 3}} and "body" not in it


def test_inputs_to_body_wires_the_inputs_into_the_json_body_and_leaves_params_static() -> None:
    job = _job(
        inputs={"batch_size": {"default": 10}, "provider": {"default": ""}},
        inputs_to="body",
        body={"dry": False},
        params={"limit": 3},
    )
    it = aj.render_flow(job, TARGET)["value"]["modules"][0]["value"]["input_transforms"]
    assert it["body"] == {
        "type": "javascript",
        "expr": "({batch_size: flow_input.batch_size ?? 10, provider: flow_input.provider, dry: false})",
    }
    assert it["params"] == {"type": "static", "value": {"limit": 3}}


@pytest.mark.parametrize(
    ("cron", "overlap"),
    [
        ("0 0-59/2 9-16 * * 1-5", True),
        ("0 0,30 9-16 * * 1-5", True),
        ("0 0 9-16 * * 1-5", False),
        ("0 0 6 * * 1-5", False),
    ],
)
def test_a_beat_sets_no_flow_overlap_exactly_when_it_fires_inside_the_retry_window(cron: str, overlap: bool) -> None:
    _, doc = aj.render_beat(_job(cron=cron), aj.Beat(cron=cron), TARGET)
    assert doc["no_flow_overlap"] is overlap


def test_a_beat_renders_a_schedule_at_its_own_path_or_the_flows() -> None:
    beat = {"cron": "0 */5 * * * *", "path": "u/admin/probe", "args": {"k": "v"}, "summary": "s"}
    job = _job(flow="f/pipe/probe", beats=(beat,))
    path, doc = aj.render_beat(job, job.beats[0], TARGET)
    assert path == "u/admin/probe"
    assert doc["script_path"] == "f/pipe/probe" and doc["is_flow"] is True and doc["summary"] == "s"
    assert doc["args"] == {"k": "v"} and doc["timezone"] == "Europe/London" and doc["email"] == "owner@svc.example"
    assert aj.render_beat(_job(cron="0 0 9 * * *"), aj.Beat("0 0 9 * * *"), TARGET)[0] == "u/admin/probe"
