"""The router presets against the pinned llama-server: does upstream read the rendered INI as meant?

It starts the pinned CPU build as a router (``llama-server --models-preset FILE``) and reads
``GET /models``. An option the build does not know is a startup error, so the router exits and that
is a finding; a router that starts must list every model of the profile under its id with the
profile's aliases. The model files need not exist: a preset that loads on startup fails in its own
child process, and the router keeps serving the list.
"""

from __future__ import annotations

import http.client
from typing import TYPE_CHECKING

from serve_profiles.fetch import FetchError, find_program
from serve_profiles.smoke import SmokeFailed, cpu_asset, fetch_unpacked, free_port, get_json, serving, tail
from serve_profiles.upstream import LLAMA_CPP

if TYPE_CHECKING:
    from pathlib import Path

    from serve_profiles.schema import Profile
    from serve_profiles.upstream import Upstream


def listed(body: object) -> dict[str, set[str]]:
    """``GET /models`` as model id -> aliases; an entry without a string id is left out.

    Raises:
        ValueError: the body is not a model list.
    """
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        raise ValueError(f"not a model list: {str(body)[:200]}")
    out: dict[str, set[str]] = {}
    for entry in data:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            aliases = entry.get("aliases")
            out[entry["id"]] = {a for a in aliases if isinstance(a, str)} if isinstance(aliases, list) else set()
    return out


def findings(profile: Profile, models: dict[str, set[str]]) -> list[str]:
    """Each profile model the router does not list, or lists without one of the profile's aliases."""
    out: list[str] = []
    for m in profile.models:
        if m.id not in models:
            out.append(f"the router does not list model {m.id} (it lists {sorted(models)})")
            continue
        missing = sorted(set(m.aliases) - models[m.id])
        if missing:
            out.append(f"the router lists model {m.id} without its aliases {missing}")
    return out


def check(profile: Profile, upstream: Upstream, cache: Path, platform_name: str, presets: Path) -> list[str]:
    """Start the pinned build as a router on ``presets``; returns findings.

    Raises:
        FetchError: the presets file is missing, or the build could not be fetched, verified or
            started (could not look).
    """
    if not presets.is_file():
        raise FetchError(f"no presets file at {presets}")
    build = profile.pins.llama_cpp_build
    server = find_program(
        fetch_unpacked(upstream, LLAMA_CPP, build, cpu_asset(platform_name, build), cache), "llama-server"
    )
    port = free_port()
    log = cache / "llama-server.router.log"
    argv = [str(server), "--models-preset", str(presets), "--host", "127.0.0.1", "--port", str(port)]
    try:
        with serving(argv, port, log, ready="/models", ready_s=120.0) as base:
            body = get_json(f"{base}/models", 10.0)
        return findings(profile, listed(body))
    except (SmokeFailed, OSError, ValueError, http.client.HTTPException) as e:
        return [f"{e}\n--- {' '.join(argv)}\n--- last lines of {log.name}:\n{tail(log)}"]
