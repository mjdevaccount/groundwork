"""directory: the read-modify-write over a mocked vendor API, and every refusal."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from platform_kit.http import RequestCounter
from platform_kit.service.auth.directory import AccessPolicyDirectory
from platform_kit.service.auth.users import DirectoryError, MemberDirectory

SERVICE_TOKEN = {"service_token": {"token_id": "t1"}}


def _policy(emails: list[str], **extra: Any) -> dict[str, Any]:
    include: list[Any] = [SERVICE_TOKEN, *({"email": {"email": e}} for e in emails)]
    return {"id": "p1", "decision": "allow", "include": include, "require": [{"x": 1}], "uid": "u", **extra}


class Api:
    """A vendor stand-in: GET lists policies, PUT replaces the one named."""

    def __init__(self, policies: list[dict[str, Any]], *, put_ok: bool = True) -> None:
        self.policies, self.put_ok = policies, put_ok
        self.puts: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer tok"
        if request.method == "GET":
            return httpx.Response(200, json={"success": True, "result": self.policies})
        body = json.loads(request.content)
        self.puts.append(body)
        if not self.put_ok:
            return httpx.Response(400, json={"success": False, "errors": [{"code": 12, "message": "bad"}]})
        return httpx.Response(200, json={"success": True, "result": body})


def _dir(handler: Any, counter: RequestCounter | None = None) -> AccessPolicyDirectory:
    return AccessPolicyDirectory(
        "tok",
        "acct",
        "app",
        counter=counter or RequestCounter("t_requests_total", "t"),
        inner=httpx.MockTransport(handler),
    )


def test_configured_needs_all_three_ids_and_it_is_a_member_directory() -> None:
    assert isinstance(_dir(Api([])), MemberDirectory)
    assert _dir(Api([])).configured
    assert not AccessPolicyDirectory("", "a", "b", counter=RequestCounter("t_total", "t")).configured


async def test_list_reads_only_the_email_rules_normalized_and_counts_the_request() -> None:
    counter = RequestCounter("t_requests_total", "t")
    d = _dir(Api([_policy(["B@example.test", "a@example.test"]), {"decision": "deny"}]), counter)
    assert await d.list_members() == ["a@example.test", "b@example.test"]
    assert any("access_directory" in line for line in counter.render_lines())


async def test_add_preserves_every_field_it_does_not_manage_and_strips_read_only_ones() -> None:
    api = Api([_policy(["a@example.test"])])
    assert await _dir(api).add_member(" New@Example.test") == ["a@example.test", "new@example.test"]
    (put,) = api.puts
    assert put["include"][0] == SERVICE_TOKEN and put["require"] == [{"x": 1}]
    assert "id" not in put and "uid" not in put and put["decision"] == "allow"


async def test_writes_are_idempotent() -> None:
    api = Api([_policy(["a@example.test", "b@example.test"])])
    assert await _dir(api).add_member("a@example.test") == ["a@example.test", "b@example.test"]
    assert await _dir(api).remove_member("zz@example.test") == ["a@example.test", "b@example.test"]
    assert api.puts == []
    assert await _dir(api).remove_member("B@example.test") == ["a@example.test"]


async def test_an_empty_allow_list_is_refused_at_the_lowest_level() -> None:
    api = Api([_policy(["only@example.test"])])
    with pytest.raises(DirectoryError, match="empty allow-list"):
        await _dir(api).remove_member("only@example.test")
    assert api.puts == []


@pytest.mark.parametrize(
    ("policies", "reason"),
    [([], "no 'allow' policy"), ([_policy([]), _policy([])], "2 allow-policies found")],
)
async def test_zero_or_several_allow_policies_are_refused(policies: list[dict[str, Any]], reason: str) -> None:
    with pytest.raises(DirectoryError, match=reason):
        await _dir(Api(policies)).list_members()


async def test_every_vendor_failure_is_a_caller_safe_directory_error() -> None:
    with pytest.raises(DirectoryError, match="12: bad"):
        await _dir(Api([_policy(["a@example.test"])], put_ok=False)).add_member("b@example.test")
    refused = httpx.Response(403, json={"success": False, "errors": []})
    with pytest.raises(DirectoryError, match="could not read the Access policy: unknown error"):
        await _dir(lambda r: refused).list_members()
    with pytest.raises(DirectoryError, match=r"non-JSON reply from the directory \(HTTP 502\)"):
        await _dir(lambda r: httpx.Response(502, text="<html>")).list_members()
    with pytest.raises(DirectoryError, match=r"non-JSON|could not read"):
        await _dir(lambda r: httpx.Response(200, json=["not", "a", "dict"])).list_members()

    malformed = {**_policy([]), "include": [{"email": {}}]}  # a rule without its address
    with pytest.raises(DirectoryError, match="unreadable email rule in the allow-policy: KeyError"):
        await _dir(Api([malformed])).list_members()

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(DirectoryError, match="directory unreachable: ConnectError") as e:
        await _dir(down).list_members()
    assert "tok" not in str(e.value)
