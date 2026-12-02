"""An identity proxy's allow-policy as the sign-in directory (extra `[auth]`): `users.MemberDirectory`
over Cloudflare Access, one vendor as an adapter.

SAFETY, and it is the whole design:
  * READ-MODIFY-WRITE, never a blind PUT. The vendor's policy object carries fields this does not
    model (require/exclude blocks, session settings); rebuilding it would silently drop them. The
    live policy is fetched, only its email include rules change, and the rest is sent back.
  * A write that would leave the email list EMPTY is refused here, at the lowest level, whatever
    the caller asked for: an empty allow-policy locks everyone out, including whoever would fix it.
  * More than one allow-policy is refused rather than guessed at: editing the wrong one would
    silently change nothing.

Every request goes through `platform_kit.http`, so it is counted under the consumer's metric; a
refusal, a transport failure and a non-JSON reply are each a `users.DirectoryError` with a
caller-safe message (never the token).
"""

from __future__ import annotations

from typing import Any

import httpx

from platform_kit.http import RequestCounter, async_client, bearer

from .users import DirectoryError, normalize

API = "https://api.cloudflare.com/client/v4"
_READ_ONLY = ("id", "created_at", "updated_at", "uid")


def _first_error(body: dict[str, Any]) -> str:
    errs = body.get("errors") or []
    if not errs:
        return "unknown error"
    e = errs[0]
    return f"{e.get('code')}: {e.get('message')}"


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        body = r.json()
    except ValueError as e:
        raise DirectoryError(f"non-JSON reply from the directory (HTTP {r.status_code})") from e
    return body if isinstance(body, dict) else {}


class AccessPolicyDirectory:
    """Who may sign in = the email include rules of ONE allow-policy on ONE Access application."""

    def __init__(
        self,
        token: str,
        account_id: str,
        app_id: str,
        *,
        counter: RequestCounter,
        label: str = "access_directory",
        timeout_s: float = 15.0,
        inner: httpx.AsyncBaseTransport | None = None,
        api: str = API,
    ) -> None:
        self._token, self._account, self._app = token, account_id, app_id
        self._counter, self._label, self._timeout_s, self._inner, self._api = counter, label, timeout_s, inner, api

    @property
    def configured(self) -> bool:
        return bool(self._token and self._account and self._app)

    def _client(self) -> httpx.AsyncClient:
        return async_client(
            label=self._label,
            counter=self._counter,
            timeout_s=self._timeout_s,
            headers={**bearer(self._token), "Content-Type": "application/json"},
            inner=self._inner,
        )

    def _policies_url(self) -> str:
        return f"{self._api}/accounts/{self._account}/access/apps/{self._app}/policies"

    async def _send(self, client: httpx.AsyncClient, method: str, url: str, **kw: Any) -> dict[str, Any]:
        """One request; a transport failure is a `DirectoryError` naming its type, so a caller that
        degrades on an unreachable directory degrades on this too instead of failing the page."""
        try:
            r = await client.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise DirectoryError(f"directory unreachable: {type(e).__name__}") from e
        return _json(r)

    async def _policy(self, client: httpx.AsyncClient) -> dict[str, Any]:
        """The FULL live allow-policy: everything not touched is sent straight back."""
        body = await self._send(client, "GET", self._policies_url())
        if not body.get("success"):
            raise DirectoryError(f"could not read the Access policy: {_first_error(body)}")
        allow = [p for p in body.get("result") or [] if p.get("decision") == "allow"]
        if not allow:
            raise DirectoryError("no 'allow' policy found on the Access application")
        if len(allow) > 1:
            raise DirectoryError(f"{len(allow)} allow-policies found; refusing to guess which to edit")
        policy: dict[str, Any] = allow[0]
        return policy

    @staticmethod
    def _emails(policy: dict[str, Any]) -> list[str]:
        """The email include rules. A rule this reader cannot parse is a DirectoryError, never a
        KeyError: callers degrade on DirectoryError, and a crash would read as an outage."""
        try:
            return [
                normalize(i["email"]["email"])
                for i in policy.get("include", [])
                if isinstance(i, dict) and "email" in i
            ]
        except (KeyError, TypeError, AttributeError) as e:
            raise DirectoryError(f"unreadable email rule in the allow-policy: {type(e).__name__}") from None

    async def _write_emails(self, client: httpx.AsyncClient, policy: dict[str, Any], emails: list[str]) -> list[str]:
        if not emails:
            raise DirectoryError("refusing to write an empty allow-list — that locks everyone out")
        keep = [i for i in policy.get("include", []) if not (isinstance(i, dict) and "email" in i)]
        payload = {k: v for k, v in policy.items() if k not in _READ_ONLY}
        payload["include"] = keep + [{"email": {"email": e}} for e in emails]
        body = await self._send(client, "PUT", f"{self._policies_url()}/{policy['id']}", json=payload)
        if not body.get("success"):
            raise DirectoryError(f"the directory rejected the update: {_first_error(body)}")
        return self._emails(body.get("result") or {})

    async def list_members(self) -> list[str]:
        async with self._client() as c:
            return sorted(self._emails(await self._policy(c)))

    async def add_member(self, email: str) -> list[str]:
        email = normalize(email)
        async with self._client() as c:
            policy = await self._policy(c)
            current = self._emails(policy)
            if email in current:
                return sorted(current)
            return sorted(await self._write_emails(c, policy, [*current, email]))

    async def remove_member(self, email: str) -> list[str]:
        email = normalize(email)
        async with self._client() as c:
            policy = await self._policy(c)
            current = self._emails(policy)
            if email not in current:
                return sorted(current)
            return sorted(await self._write_emails(c, policy, [e for e in current if e != email]))
