"""The CPU smoke: boot the pinned llama-server with the profile's flags and get one real completion.

It fetches the pinned b-build's CPU release for the machine it runs on and the profile's small
public smoke model (both verified by sha256), starts ``llama-server`` with the smoke target's
flags minus the GPU-only ones (`schema.GPU_ONLY_FLAGS`), waits for ``/health``, and asks for one
chat completion. It passes only when the completion produced tokens and text, and, when the
flags ask for speculative decoding, when the server reports drafted tokens: a draft type the
model cannot serve is a startup error on some builds and a silent no-op on others, and the
second must fail here too.

What it catches: a pinned build whose flag surface moved (a flag renamed or dropped fails the
boot), on a hosted runner, before any box takes the pin. A download that fails is `FetchError`
(could not look); a boot or completion that fails is `SmokeFailed` (a finding).
"""

from __future__ import annotations

import contextlib
import http.client
import json
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING

from serve_profiles.fetch import FetchError, extract, fetch_asset, fetch_url, find_program
from serve_profiles.schema import GPU_ONLY_FLAGS
from serve_profiles.upstream import LLAMA_CPP, LLAMA_SWAP

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

    from serve_profiles.schema import Artifact, Profile
    from serve_profiles.upstream import Upstream

_PROMPT = "Reply with one short sentence: what is a GGUF file?"


class SmokeFailed(Exception):
    """The server did not boot, or did not complete."""


def runner_platform(system: str | None = None, machine: str | None = None) -> str | None:
    """The release asset family for this machine (``win-x64`` / ``ubuntu-x64``), or ``None``."""
    system = sys.platform if system is None else system
    machine = (platform.machine() if machine is None else machine).lower()
    if machine not in ("x86_64", "amd64"):
        return None
    if system == "win32":
        return "win-x64"
    if system.startswith("linux"):
        return "ubuntu-x64"
    return None


def cpu_asset(platform_name: str, build: str) -> str:
    """The name of llama.cpp's CPU release archive for one platform and build."""
    if platform_name == "win-x64":
        return f"llama-{build}-bin-win-cpu-x64.zip"
    return f"llama-{build}-bin-ubuntu-x64.tar.gz"


def swap_asset(platform_name: str, version: str) -> str:
    """The name of llama-swap's release archive for one platform and version (``v277``)."""
    n = version.removeprefix("v")
    if platform_name == "win-x64":
        return f"llama-swap_{n}_windows_amd64.zip"
    return f"llama-swap_{n}_linux_amd64.tar.gz"


def fetch_unpacked(upstream: Upstream, repo: str, tag: str, asset: str, cache: Path) -> Path:
    """A release's archive fetched, verified and unpacked into ``cache``; the directory it is in.

    Raises:
        FetchError: the archive could not be fetched, verified or unpacked.
    """
    return extract(fetch_asset(upstream, repo, tag, asset, cache), cache / f"{asset}.d")


def _hf_url(a: Artifact) -> str:
    return f"https://huggingface.co/{a.hf_repo}/resolve/{a.revision}/{a.remote_file}"


def fetch_model(a: Artifact, cache: Path) -> Path:
    """A smoke model file, fetched at its pinned revision and verified.

    Raises:
        FetchError: the download failed or did not match its sha256.
    """
    return fetch_url(_hf_url(a), a.sha256, cache / a.file)


def free_port() -> int:
    """A TCP port nothing on the loopback interface is listening on right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def smoke_argv(profile: Profile, server: Sequence[str], gguf: Path, mmproj: Path | None, port: int) -> list[str]:
    """The command line: ``server`` (a program and any leading words), the files, and the flags.

    The GPU-only flags are dropped; every other flag of the smoke target is passed as written.
    """
    target = profile.model(profile.smoke.target)
    assert target is not None  # the schema refuses a smoke target that is not a model
    argv = [*server, "--host", "127.0.0.1", "--port", str(port), "--model", str(gguf)]
    if mmproj is not None:
        argv += ["--mmproj", str(mmproj)]
    for f in target.flags:
        if f.name not in GPU_ONLY_FLAGS:
            argv += f.argv()
    return argv


@dataclass(frozen=True)
class Completion:
    """What the one completion returned."""

    text: str
    tokens: int
    drafted: int | None
    accepted: int | None


def _get(url: str, timeout: float) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            status: int = r.status
            return status
    except urllib.error.HTTPError as e:
        e.close()  # the error holds the response body open
        return e.code


def get_json(url: str, timeout: float) -> object:
    """The JSON body at ``url``.

    Raises:
        OSError: the request failed or answered an HTTP error.
        ValueError: the body is not JSON.
    """
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        e.close()  # the error holds the response body open
        raise OSError(f"HTTP {e.code}") from None


def _post(url: str, payload: dict[str, object], timeout: float) -> dict[str, object]:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body: dict[str, object] = json.load(r)
            return body
    except urllib.error.HTTPError as e:
        e.close()  # the error holds the response body open
        raise OSError(f"HTTP {e.code}") from None


def parse_completion(body: dict[str, object]) -> Completion:
    """The text, token count and draft counters of a ``/v1/chat/completions`` response.

    The text is the message content, or its reasoning content when a thinking model spent the
    whole budget there.

    Raises:
        SmokeFailed: the response is not a completion.
    """
    choices = body.get("choices")
    message = _obj(choices[0]).get("message") if isinstance(choices, list) and choices else None
    tokens = _obj(body.get("usage")).get("completion_tokens")
    if not isinstance(message, dict) or not isinstance(tokens, int):
        raise SmokeFailed(f"not a chat completion: {json.dumps(body)[:400]}")
    text = message.get("content") or message.get("reasoning_content") or ""
    timings = _obj(body.get("timings"))
    return Completion(
        text=text.strip() if isinstance(text, str) else "",
        tokens=tokens,
        drafted=_int(timings.get("draft_n")),
        accepted=_int(timings.get("draft_n_accepted")),
    )


def _obj(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _int(value: object) -> int | None:
    return value if isinstance(value, int) else None


def judge(completion: Completion, *, speculative: bool) -> None:
    """Pass only a real completion (and, with speculative decoding, one that drafted).

    Raises:
        SmokeFailed: no tokens, no text, or no drafted tokens where the flags ask for drafting.
    """
    if completion.tokens < 1 or not completion.text:
        raise SmokeFailed(f"the completion produced no text ({completion.tokens} token(s))")
    if speculative and not completion.drafted:
        raise SmokeFailed("the flags ask for speculative decoding, but the server drafted no tokens")


@contextlib.contextmanager
def serving(
    argv: Sequence[str], port: int, log: Path, *, ready: str = "/health", ready_s: float = 300.0
) -> Iterator[str]:
    """Start a server, yield its base URL once ``ready`` answers 200, and stop it on the way out.

    Raises:
        SmokeFailed: the server exited, or ``ready`` did not answer 200 within ``ready_s``.
        FetchError: the binary could not be started (could not look).
    """
    base = f"http://127.0.0.1:{port}"
    with log.open("wb") as out:
        try:
            proc = subprocess.Popen(list(argv), stdout=out, stderr=subprocess.STDOUT)
        except OSError as e:
            raise FetchError(f"could not start {argv[0]}: {e}") from e
        try:
            deadline = time.monotonic() + ready_s
            while True:
                code = proc.poll()
                if code is not None:
                    raise SmokeFailed(f"the server exited with code {code} before it was ready")
                try:
                    if _get(base + ready, 2.0) == 200:
                        break
                except OSError:
                    pass  # not listening yet
                if time.monotonic() > deadline:
                    raise SmokeFailed(f"the server was not healthy after {ready_s:.0f}s")
                time.sleep(0.5)
            yield base
        finally:
            proc.kill()
            proc.wait()


def boot_and_complete(
    argv: Sequence[str], port: int, log: Path, *, ready_s: float = 300.0, reply_s: float = 300.0
) -> Completion:
    """Start the server, wait until it is healthy, ask for one completion, and stop it.

    Raises:
        SmokeFailed: the server exited, never became healthy, or did not complete.
        FetchError: the binary could not be started (could not look).
    """
    with serving(argv, port, log, ready_s=ready_s) as base:
        payload: dict[str, object] = {"messages": [{"role": "user", "content": _PROMPT}], "max_tokens": 32}
        try:
            body = _post(f"{base}/v1/chat/completions", payload, reply_s)
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise SmokeFailed(f"the completion request failed: {e}") from e
        return parse_completion(body)


def tail(path: Path, lines: int = 40) -> str:
    """The last ``lines`` lines of a log, or a note that there is none."""
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return f"(no log at {path})"


def run(profile: Profile, upstream: Upstream, cache: Path, platform_name: str) -> Completion:
    """The whole smoke on this machine.

    Raises:
        FetchError: a download did not finish or verify (could not look).
        SmokeFailed: the server did not boot or complete (a finding).
    """
    build = profile.pins.llama_cpp_build
    unpacked = fetch_unpacked(upstream, LLAMA_CPP, build, cpu_asset(platform_name, build), cache)
    server = find_program(unpacked, "llama-server")
    gguf = fetch_model(profile.smoke.gguf, cache)
    mmproj = fetch_model(profile.smoke.mmproj, cache) if profile.smoke.mmproj is not None else None
    port = free_port()
    argv = smoke_argv(profile, [str(server)], gguf, mmproj, port)
    log = cache / "llama-server.smoke.log"
    try:
        completion = boot_and_complete(argv, port, log)
        target = profile.model(profile.smoke.target)
        judge(completion, speculative=target is not None and target.flag("--spec-type") is not None)
    except SmokeFailed as e:
        raise SmokeFailed(f"{e}\n--- {' '.join(argv)}\n--- last lines of {log.name}:\n{tail(log)}") from e
    return completion


def swap_validate(
    profile: Profile, upstream: Upstream, cache: Path, platform_name: str, config: Path
) -> tuple[int, str]:
    """``llama-swap -validate`` at the pinned version against a rendered config: (exit code, output).

    Raises:
        FetchError: the config is not a file, or llama-swap could not be fetched, verified or run to
            the end (could not look).
    """
    if not config.is_file():
        raise FetchError(f"no config at {config}")  # llama-swap would exit 1 for it, a false REJECTED
    version = profile.pins.llama_swap
    unpacked = fetch_unpacked(upstream, LLAMA_SWAP, version, swap_asset(platform_name, version), cache)
    program = find_program(unpacked, "llama-swap")
    try:
        done = subprocess.run(
            [str(program), "-validate", "-config", str(config)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FetchError(f"llama-swap -validate did not run to the end: {e}") from e
    return done.returncode, (done.stdout + done.stderr).strip()
