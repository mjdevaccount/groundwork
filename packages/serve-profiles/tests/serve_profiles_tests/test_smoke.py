"""The smoke against a stand-in server: it passes only a real completion, and says why it did not."""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from serve_profiles import smoke
from serve_profiles.fetch import FetchError, fetch_url
from serve_profiles.smoke import Completion, SmokeFailed

from ._fakes import FakeUpstream, asset, data, profile, sha

FAKE = [sys.executable, str(Path(__file__).with_name("fake_server.py"))]


@pytest.mark.parametrize(
    ("system", "machine", "want"),
    [
        ("win32", "AMD64", "win-x64"),
        ("linux", "x86_64", "ubuntu-x64"),
        ("darwin", "x86_64", None),
        ("linux", "aarch64", None),
    ],
)
def test_runner_platform(system: str, machine: str, want: str | None) -> None:
    assert smoke.runner_platform(system, machine) == want


def test_runner_platform_reads_this_machine() -> None:
    assert smoke.runner_platform() in {"win-x64", "ubuntu-x64", None}


def test_asset_names() -> None:
    assert smoke.cpu_asset("win-x64", "b1") == "llama-b1-bin-win-cpu-x64.zip"
    assert smoke.cpu_asset("ubuntu-x64", "b1") == "llama-b1-bin-ubuntu-x64.tar.gz"
    assert smoke.swap_asset("win-x64", "v277") == "llama-swap_277_windows_amd64.zip"
    assert smoke.swap_asset("ubuntu-x64", "v277") == "llama-swap_277_linux_amd64.tar.gz"


def test_the_argv_drops_only_the_gpu_flags() -> None:
    argv = smoke.smoke_argv(profile(), ["srv"], Path("m.gguf"), Path("p.gguf"), 9)
    assert argv[:9] == ["srv", "--host", "127.0.0.1", "--port", "9", "--model", "m.gguf", "--mmproj", "p.gguf"]
    assert "-ngl" not in argv
    assert argv[argv.index("--spec-type") + 1] == "draft-mtp"
    assert "--kv-unified" in argv and "--no-warmup" in argv
    assert "--mmproj" not in smoke.smoke_argv(profile(), ["srv"], Path("m.gguf"), None, 9)


@pytest.mark.parametrize(
    ("body", "want"),
    [
        (
            {"choices": [{"message": {"content": " Hi "}}], "usage": {"completion_tokens": 2}},
            Completion("Hi", 2, None, None),
        ),
        (
            {
                "choices": [{"message": {"content": None, "reasoning_content": "thinking"}}],
                "usage": {"completion_tokens": 3},
                "timings": {"draft_n": 4, "draft_n_accepted": 1},
            },
            Completion("thinking", 3, 4, 1),
        ),
        ({"choices": [{"message": {"content": 7}}], "usage": {"completion_tokens": 1}}, Completion("", 1, None, None)),
    ],
)
def test_parse_completion(body: dict[str, object], want: Completion) -> None:
    assert smoke.parse_completion(body) == want


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"choices": []},
        {"choices": [{"message": "x"}], "usage": {"completion_tokens": 1}},
        {"choices": [{"message": {}}], "usage": {}},
    ],
)
def test_a_body_that_is_not_a_completion(body: dict[str, object]) -> None:
    with pytest.raises(SmokeFailed, match="not a chat completion"):
        smoke.parse_completion(body)


def test_judge() -> None:
    smoke.judge(Completion("hi", 1, None, None), speculative=False)
    smoke.judge(Completion("hi", 1, 4, 2), speculative=True)
    with pytest.raises(SmokeFailed, match="no text"):
        smoke.judge(Completion("", 1, None, None), speculative=False)
    with pytest.raises(SmokeFailed, match="no text"):
        smoke.judge(Completion("hi", 0, None, None), speculative=False)
    with pytest.raises(SmokeFailed, match="drafted no tokens"):
        smoke.judge(Completion("hi", 1, 0, 0), speculative=True)


def _boot(mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kw: float) -> Completion:
    monkeypatch.setenv("FAKE_MODE", mode)
    port = smoke.free_port()
    return smoke.boot_and_complete([*FAKE, "--port", str(port), "--jinja"], port, tmp_path / "s.log", **kw)


def test_boot_and_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _boot("ok", tmp_path, monkeypatch) == Completion("A model file.", 5, 6, 3)
    assert "argv: --port" in smoke.tail(tmp_path / "s.log")
    assert _boot("loading", tmp_path, monkeypatch).tokens == 5


def test_a_server_that_exits_is_a_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SmokeFailed, match="exited with code 3"):
        _boot("exit", tmp_path, monkeypatch)


def test_a_server_that_never_gets_healthy_is_a_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SmokeFailed, match="not healthy after"):
        _boot("never", tmp_path, monkeypatch, ready_s=1.0)


@pytest.mark.parametrize("mode", ["garbage", "error"])
def test_a_server_that_answers_garbage_is_a_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    with pytest.raises(SmokeFailed, match="completion request failed"):
        _boot(mode, tmp_path, monkeypatch)


def test_a_binary_that_cannot_start_is_could_not_look(tmp_path: Path) -> None:
    with pytest.raises(FetchError, match="could not start"):
        smoke.boot_and_complete([str(tmp_path / "no-such-server")], smoke.free_port(), tmp_path / "s.log")


def test_tail_of_a_missing_log() -> None:
    assert smoke.tail(Path("/nonexistent/serve-profiles.log")).startswith("(no log at")


def _zip(path: Path, members: dict[str, bytes]) -> bytes:
    with zipfile.ZipFile(path, "w") as z:
        for name, body in members.items():
            z.writestr(name, body)
    return path.read_bytes()


def _tgz(path: Path, members: dict[str, bytes]) -> bytes:
    with tarfile.open(path, "w:gz") as t:
        for name, body in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), 0o755
            t.addfile(info, io.BytesIO(body))
    return path.read_bytes()


def _upstream_with_builds(tmp_path: Path) -> FakeUpstream:
    """The pinned CPU builds and llama-swap archives, served from local files."""
    src = tmp_path / "upstream"
    src.mkdir()
    up = FakeUpstream()
    cpu_win = _zip(src / "w.zip", {"llama-server.exe": b"x"})
    cpu_lin = _tgz(src / "l.tgz", {"build/bin/llama-server": b"x"})
    up.add(
        "ggml-org/llama.cpp",
        "b12359",
        asset("llama-b12359-bin-win-cpu-x64.zip", (src / "w.zip").as_uri(), sha(cpu_win)),
        asset("llama-b12359-bin-ubuntu-x64.tar.gz", (src / "l.tgz").as_uri(), sha(cpu_lin)),
    )
    sw_win = _zip(src / "sw.zip", {"llama-swap.exe": b"x"})
    sw_lin = _tgz(src / "sl.tgz", {"llama-swap": b"x"})
    up.add(
        "mostlygeek/llama-swap",
        "v277",
        asset("llama-swap_277_windows_amd64.zip", (src / "sw.zip").as_uri(), sha(sw_win)),
        asset("llama-swap_277_linux_amd64.tar.gz", (src / "sl.tgz").as_uri(), sha(sw_lin)),
    )
    return up


def _local_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A profile whose smoke model and projector are local files, and fetch_url reading them."""
    d = data()
    for key in ("gguf", "mmproj"):
        body = f"{key} weights".encode()
        d["smoke"][key]["sha256"] = sha(body)
        (tmp_path / d["smoke"][key]["file"]).write_bytes(body)

    def local(url: str, sha256: str, dest: Path) -> Path:
        assert url.startswith("https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/resolve/cf8a611f")
        return fetch_url((tmp_path / dest.name).as_uri(), sha256, dest)

    monkeypatch.setattr(smoke, "fetch_url", local)
    return d


@pytest.mark.parametrize("plat", ["win-x64", "ubuntu-x64"])
def test_run_fetches_everything_then_boots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plat: str) -> None:
    d = _local_models(tmp_path, monkeypatch)
    seen: list[list[str]] = []

    def boot(argv: list[str], port: int, log: Path) -> Completion:
        seen.append(argv)
        return Completion("hi", 2, 5, 2)

    monkeypatch.setattr(smoke, "boot_and_complete", boot)
    done = smoke.run(profile(d), _upstream_with_builds(tmp_path), tmp_path / "cache", plat)
    assert done == Completion("hi", 2, 5, 2)
    assert Path(seen[0][0]).name.startswith("llama-server")
    assert seen[0][seen[0].index("--model") + 1].endswith("Qwen3.5-0.8B-UD-IQ2_M.gguf")


def test_run_says_what_failed_and_shows_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = _local_models(tmp_path, monkeypatch)
    del d["smoke"]["mmproj"]

    def boot(argv: list[str], port: int, log: Path) -> Completion:
        log.write_text("load_model: failed to create MTP context\n", encoding="utf-8")
        return Completion("hi", 2, None, None)  # drafted nothing, though the flags ask for draft-mtp

    monkeypatch.setattr(smoke, "boot_and_complete", boot)
    with pytest.raises(SmokeFailed, match="drafted no tokens") as exc:
        smoke.run(profile(d), _upstream_with_builds(tmp_path), tmp_path / "cache", "win-x64")
    assert "failed to create MTP context" in str(exc.value)
    assert "--mmproj" not in str(exc.value)


def test_run_without_a_draft_flag_does_not_ask_for_drafts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = _local_models(tmp_path, monkeypatch)
    d["models"][0]["flags"] = [f for f in d["models"][0]["flags"] if not f.startswith("--spec-")]
    monkeypatch.setattr(smoke, "boot_and_complete", lambda argv, port, log: Completion("hi", 2, None, None))
    assert smoke.run(profile(d), _upstream_with_builds(tmp_path), tmp_path / "cache", "win-x64").drafted is None


def test_run_could_not_look(tmp_path: Path) -> None:
    with pytest.raises(FetchError):
        smoke.run(profile(), FakeUpstream(), tmp_path, "win-x64")


@pytest.mark.parametrize(("plat", "code"), [("win-x64", 0), ("ubuntu-x64", 1)])
def test_swap_validate_runs_the_pinned_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plat: str, code: int
) -> None:
    class Done:
        returncode, stdout, stderr = code, "config is valid: 6 model(s)\n", ""

    ran: list[list[str]] = []

    def fake_run(argv: list[str], **kw: object) -> Done:
        ran.append(argv)
        return Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    (tmp_path / "cfg.yaml").write_text("models: {}\n", encoding="utf-8")
    got = smoke.swap_validate(profile(), _upstream_with_builds(tmp_path), tmp_path / "c", plat, tmp_path / "cfg.yaml")
    assert got == (code, "config is valid: 6 model(s)")
    assert Path(ran[0][0]).name.startswith("llama-swap") and ran[0][1:3] == ["-validate", "-config"]


def test_swap_validate_could_not_look(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    up = _upstream_with_builds(tmp_path)
    with pytest.raises(FetchError, match="no config at"):  # llama-swap exits 1 for it: a false REJECTED
        smoke.swap_validate(profile(), up, tmp_path / "c", "win-x64", tmp_path / "absent.yaml")
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text("models: {}\n", encoding="utf-8")

    def hung(argv: list[str], **kw: object) -> None:
        raise subprocess.TimeoutExpired(argv, 120)

    monkeypatch.setattr(subprocess, "run", hung)
    with pytest.raises(FetchError, match="did not run to the end"):
        smoke.swap_validate(profile(), up, tmp_path / "c", "win-x64", cfg)


def test_get_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "ok")
    port = smoke.free_port()
    with smoke.serving([*FAKE, "--port", str(port)], port, tmp_path / "s.log", ready="/models") as base:
        assert smoke.get_json(f"{base}/models", 5.0) == {"data": []}
    monkeypatch.setenv("FAKE_MODE", "never")
    port = smoke.free_port()
    log = tmp_path / "s.log"
    with (
        pytest.raises(SmokeFailed, match="not healthy"),
        smoke.serving([*FAKE, "--port", str(port)], port, log, ready_s=1.0),
    ):
        pass


def test_get_json_on_an_http_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "never")  # every GET answers 503
    port = smoke.free_port()
    proc = subprocess.Popen([*FAKE, "--port", str(port)], stdout=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                smoke.get_json(f"http://127.0.0.1:{port}/models", 2.0)
            except OSError as e:
                if "HTTP 503" in str(e):
                    break
        else:  # pragma: no cover -- the stand-in never answered
            pytest.fail("no HTTP 503")
    finally:
        proc.kill()
        proc.wait()
