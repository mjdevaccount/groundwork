"""domain.identity: fail-closed config, the caller map, the log-line hash, the Host allow-list."""

from __future__ import annotations

from typing import Any

import pytest

from content_data.research.mcp.domain.identity import (
    CALLER_MAX,
    ConfigError,
    allowed_hosts,
    build_config,
    caller_for,
    normalise_team,
    parse_clients,
    query_hash,
)

TEAM = "https://t.cloudflareaccess.com"
BASE: dict[str, Any] = {
    "upstream": "http://mw.test:9300",
    "bearer": "b",
    "team_domain": TEAM,
    "audiences": "a" * 64,
    "public_host": "h.example",
}


@pytest.mark.parametrize("key", sorted(BASE))
def test_refuses_to_start_without_any_required_value(key: str) -> None:
    with pytest.raises(ConfigError, match="refusing to start"):
        build_config(**{**BASE, key: "  "})


def test_every_missing_value_is_named_at_once() -> None:
    with pytest.raises(ConfigError) as e:
        build_config(**{**BASE, "bearer": "", "audiences": ""})
    assert "RESEARCH_AUTH_TOKEN" in str(e.value)
    assert "RESEARCH_MCP_CF_AUD" in str(e.value)


def test_audience_list_parsed_and_empty_list_refused() -> None:
    assert build_config(**{**BASE, "audiences": " a ,, c "}).audiences == ("a", "c")
    with pytest.raises(ConfigError, match="names no audience"):
        build_config(**{**BASE, "audiences": " , ,"})


def test_team_domain_normalised() -> None:
    assert normalise_team("x.cloudflareaccess.com/") == "https://x.cloudflareaccess.com"
    assert normalise_team("") == ""
    cfg = build_config(**{**BASE, "team_domain": "x.cloudflareaccess.com"})
    assert cfg.team_domain == "https://x.cloudflareaccess.com"


def test_caller_for() -> None:
    assert caller_for({"common_name": "abc.access"}, {"abc.access": "ws"}) == "mcp:ws"
    assert caller_for({"common_name": "", "sub": "zzzzzzzzzz"}, {}) == "mcp:zzzzzzzz"
    assert caller_for({}, {}) == "mcp:unknown"
    assert len(caller_for({"common_name": "x"}, {"x": "y" * 50})) == CALLER_MAX
    # a service token is named by its client id even if an email claim is present
    both = {"common_name": "abc.access", "email": "a@b.test"}
    assert caller_for(both, {"a@b.test": "p"}) == "mcp:abc.acce"
    assert caller_for({"email": "A@B.test", "sub": "u"}, {"a@b.test": "browser"}) == "mcp:browser"
    assert caller_for({"email": "someone@b.test"}, {}) == "mcp:someone"


def test_parse_clients_lowercases_email_keys_only() -> None:
    parsed = parse_clients("ABC.access=ws, Op@X.test = browser ,bad,=x")
    assert parsed == {"ABC.access": "ws", "op@x.test": "browser"}


def test_query_hash_is_stable_and_opaque() -> None:
    assert query_hash("alpha") == query_hash("alpha") != query_hash("beta")
    assert len(query_hash("alpha")) == 16
    assert "alpha" not in query_hash("alpha")


def test_allowed_hosts_name_the_public_host_loopback_and_extras() -> None:
    cfg = build_config(**BASE, extra_hosts="svc, svc:*, b.lan")
    assert set(allowed_hosts(cfg)) == {
        "h.example",
        "localhost",
        "localhost:*",
        "127.0.0.1",
        "127.0.0.1:*",
        "svc",
        "svc:*",
        "b.lan",
    }
    assert build_config(**BASE, clients="k=v", port=1).clients == {"k": "v"}
