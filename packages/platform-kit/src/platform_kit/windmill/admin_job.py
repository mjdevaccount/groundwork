"""One declaration per scheduled admin-run job, rendered into a Windmill flow and its schedules (extra
`[windmill]`).

A cron'd `/admin/run/<kind>` otherwise costs a route, an admin-run declaration, a flow file, a
schedule file and an inline step body: the same few facts (kind, timeout, cron, args) in four
copies kept in agreement by nobody. Here the facts are said ONCE, as keywords of one call, and:

    build(kind, kw)          -> (the `AdminRuns.declare` keywords, an `AdminJob`)
    render_flow(job, target) -> the flow document: one step on the shipped `post_admin_run`
                                template, the shed retry, the failure handler, the inputs schema
    render_beat(job, beat, target) -> (schedule path, schedule document) for one cron beat

`build` is the ONE reading of the keywords, so a decorator that declares the kind at import and a
tree lint that reads the same call from source by AST cannot interpret it two ways. The renderers
are pure: a tree check compares their output to the files and fails on drift; a writer renders.

`Target` is the deployment the flows call: the service URL, the variable holding its key, the
error handler, the timezone and the owner email. Nothing about a consumer is defaulted here.

What stays hand-written in the consumer's tree: a flow with more than one step, a gate in front,
a check on a 200's body. Render what is regular; let the irregular say why it is.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from platform_kit.windmill.cron import needs_no_overlap
from platform_kit.windmill.shed import SHED_RETRY

__all__ = [
    "DEFAULT_ROUTE",
    "FLOW_PREFIX",
    "JOB_KEYS",
    "SHARED_STEP",
    "SPEC_KEYS",
    "AdminJob",
    "Beat",
    "Target",
    "build",
    "render_beat",
    "render_flow",
]

#: Where the shipped `post_admin_run` template is placed by default, and the folder a job's flow
#: defaults into (`<FLOW_PREFIX><kind>`).
SHARED_STEP = "u/admin/post_admin_run"
FLOW_PREFIX = "u/admin/"
DEFAULT_ROUTE = "/admin/run"

#: Keywords of the admin-run SPEC (`platform_kit.service.admin_run.AdminRuns.declare`); every other
#: keyword describes the job's flow and schedules.
SPEC_KEYS = frozenset({"idempotent", "expect_s", "note", "learn_kind", "tags"})
JOB_KEYS = frozenset(
    {
        "summary",
        "description",
        "flow",
        "cron",
        "beats",
        "inputs",
        "params",
        "body",
        "timeout_s",
        "step_id",
        "route",
        "inputs_to",
    }
)
_CRON = re.compile(r"^\S+( \S+){5}$")  # Windmill crons carry SECONDS: six fields
_IDENT = re.compile(r"^[A-Za-z_]\w*$")


@dataclass(frozen=True)
class Target:
    """The deployment every rendered flow calls. `key_variable` is the Windmill variable PATH holding
    the service's key (the value never appears in a flow)."""

    service_url: str
    key_variable: str
    handler: str
    timezone: str
    email: str
    step: str = SHARED_STEP

    def __post_init__(self) -> None:
        names = ("service_url", "key_variable", "handler", "timezone", "email", "step")
        blank = [k for k in names if not getattr(self, k).strip()]
        if blank:
            raise ValueError(f"Target: {blank} must be non-blank")


@dataclass(frozen=True)
class Beat:
    """One schedule of a job."""

    cron: str
    args: Mapping[str, Any] = field(default_factory=dict)
    path: str | None = None  # the schedule's own path; None = the flow's path
    summary: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class AdminJob:
    """One job. `inputs` are flow inputs, name -> JSON-schema property; a property's `default` is baked
    into the step's expression, so an undefined input sends what the flow says. Each input is passed
    under its own name, as a query param or (`inputs_to="body"`, for a route that reads a JSON body)
    a body field. Every rendered step carries `SHED_RETRY`: it is policy, not a per-job choice."""

    kind: str
    summary: str
    flow: str = ""  # Windmill flow path; "" = FLOW_PREFIX + kind
    description: str = ""
    beats: tuple[Beat, ...] = ()
    inputs: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    inputs_to: str = "params"
    params: Mapping[str, Any] | None = None  # static query params
    body: Mapping[str, Any] | None = None  # static JSON body ({} sends {})
    timeout_s: float = 120.0
    step_id: str = "run"
    route: str = DEFAULT_ROUTE

    def __post_init__(self) -> None:
        if not self.flow:
            object.__setattr__(self, "flow", f"{FLOW_PREFIX}{self.kind}")
        for b in self.beats:
            if not _CRON.match(b.cron):
                raise ValueError(
                    f"admin job {self.kind!r}: cron {b.cron!r} is not six fields (Windmill crons start with SECONDS)"
                )
        paths = [b.path or self.flow for b in self.beats]
        if len(set(paths)) != len(paths):
            raise ValueError(f"admin job {self.kind!r}: two beats share a schedule path {paths}")
        if self.inputs_to not in ("params", "body"):
            raise ValueError(f"admin job {self.kind!r}: inputs_to {self.inputs_to!r} -- 'params' or 'body'")
        bad = [n for n in [*self.inputs, *(self.params or {}), *(self.body or {})] if not _IDENT.match(n)]
        if bad:
            raise ValueError(f"admin job {self.kind!r}: param names must be identifiers: {bad}")


def build(kind: str, kw: Mapping[str, Any]) -> tuple[dict[str, Any], AdminJob]:
    """Split one declaration's keywords into (`AdminRuns.declare` keywords, `AdminJob`). `cron` is one
    beat, `beats` several (dicts or `Beat`s); both at once, or an unknown keyword, is a TypeError."""
    unknown = set(kw) - SPEC_KEYS - JOB_KEYS
    if unknown:
        raise TypeError(f"admin_job({kind!r}): unknown keyword(s) {sorted(unknown)}")
    if "cron" in kw and "beats" in kw:
        raise TypeError(f"admin_job({kind!r}): pass `cron` (one beat) OR `beats`, not both")
    spec = {k: v for k, v in kw.items() if k in SPEC_KEYS}
    job = {k: v for k, v in kw.items() if k in JOB_KEYS - {"cron", "beats"}}
    beats = [{"cron": kw["cron"]}] if "cron" in kw else list(kw.get("beats", ()))
    job["beats"] = tuple(b if isinstance(b, Beat) else Beat(**b) for b in beats)
    return spec, AdminJob(kind=kind, **job)


def _static(v: Any) -> dict[str, Any]:
    return {"type": "static", "value": v}


def _members(inputs: Mapping[str, Mapping[str, Any]], static: Mapping[str, Any] | None) -> str:
    """A javascript object expression: each input read from flow_input (its default baked in), then
    the static members."""
    out = []
    for name, prop in inputs.items():
        d = prop.get("default")
        out.append(f"{name}: flow_input.{name}" + ("" if d in (None, "") else f" ?? {json.dumps(d)}"))
    out += [f"{k}: {json.dumps(v)}" for k, v in (static or {}).items()]
    return "({" + ", ".join(out) + "})"


def _step_inputs(job: AdminJob, target: Target) -> dict[str, Any]:
    it: dict[str, Any] = {
        "service_url": _static(target.service_url),
        "key_variable": _static(target.key_variable),
        "kind": _static(job.kind),
    }
    if job.route != DEFAULT_ROUTE:
        it["route"] = _static(job.route)
    to_body = bool(job.inputs) and job.inputs_to == "body"
    if job.inputs and not to_body:
        it["params"] = {"type": "javascript", "expr": _members(job.inputs, job.params)}
    elif job.params:
        it["params"] = _static(dict(job.params))
    if to_body:
        it["body"] = {"type": "javascript", "expr": _members(job.inputs, job.body)}
    elif job.body is not None:
        it["body"] = _static(dict(job.body))
    it["timeout"] = _static(float(job.timeout_s))
    return it


_SCHEMA_TYPES: dict[type, str] = {bool: "boolean", int: "integer", float: "number", dict: "object", list: "array"}


def _schema_type(prop: Mapping[str, Any]) -> str:
    return _SCHEMA_TYPES.get(type(prop.get("default")), "string")


def render_flow(job: AdminJob, target: Target) -> dict[str, Any]:
    """The flow document (parsed form) the declaration implies."""
    step: dict[str, Any] = {
        "id": job.step_id,
        "summary": f"POST {job.route}/{job.kind}",
        "value": {"type": "script", "path": target.step, "input_transforms": _step_inputs(job, target)},
        "retry": copy.deepcopy(SHED_RETRY),
    }
    doc: dict[str, Any] = {"summary": job.summary}
    if job.description:
        doc["description"] = job.description
    failure = {
        "id": "failure",
        "value": {
            "type": "script",
            "input_transforms": {"error": {"type": "javascript", "expr": "error"}},
            "path": target.handler,
        },
    }
    doc["value"] = {"modules": [step], "failure_module": failure}
    doc["schema"] = {
        "type": "object",
        "properties": {n: {"type": _schema_type(p), **p} for n, p in job.inputs.items()},
        "required": [],
    }
    return doc


def render_beat(job: AdminJob, beat: Beat, target: Target) -> tuple[str, dict[str, Any]]:
    """(schedule path, schedule document) for one beat. `no_flow_overlap` is set when the cron can
    fire again before a run could finish (`cron.needs_no_overlap`)."""
    doc: dict[str, Any] = {}
    if beat.summary:
        doc["summary"] = beat.summary
    doc.update(
        {
            "args": dict(beat.args),
            "cron_version": "v2",
            "email": target.email,
            "enabled": beat.enabled,
            "is_flow": True,
            "no_flow_overlap": needs_no_overlap(beat.cron),
            "schedule": beat.cron,
            "script_path": job.flow,
            "timezone": target.timezone,
            "ws_error_handler_muted": False,
        }
    )
    return beat.path or job.flow, doc
