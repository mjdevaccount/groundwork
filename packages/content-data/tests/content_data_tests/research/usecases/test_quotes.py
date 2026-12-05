"""quotes: the get_quote tool -- the line the model reads, the 30 s cache, fail-open, the ledger rows."""

from __future__ import annotations

from typing import Any

from content_data.research.usecases.quotes import MAX_SYMBOLS, Quotes, quote_line

META = {
    "symbol": "ACME",
    "exchangeName": "PCX",
    "regularMarketPrice": 601.25,
    "currency": "USD",
    "chartPreviousClose": 600.0,
    "regularMarketOpen": 600.5,
    "regularMarketVolume": 1000,
    "regularMarketTime": 1764864000,
}


class Ledger:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def write(self, kind: str, provider: str, **kw: Any) -> None:
        self.rows.append({"kind": kind, "provider": provider, **kw})


class TestQuoteLine:
    def test_the_full_line_keeps_cents_and_the_utc_stamp(self):
        line = quote_line("ACME", META)
        assert line.startswith("ACME (PCX): 601.25 USD; prev close 600.0, change +1.25 (+0.21%)")
        assert "open 600.5" in line and "volume 1000" in line
        assert line.endswith("as of 2025-12-04 16:00:00 UTC")

    def test_no_price_says_check_the_symbol(self):
        assert quote_line("ZZZ", {}) == "ZZZ: no price returned - check the ticker symbol"


class TestQuotes:
    def test_a_repeat_ask_is_served_from_cache_and_ledgered_as_a_hit(self):
        calls: list[str] = []
        ledger = Ledger()

        def fetch(sym: str) -> dict[str, Any]:
            calls.append(sym)
            return META

        q = Quotes(fetch, ledger)
        assert q.get("acme") == q.get("ACME")
        assert calls == ["ACME"]
        assert [r.get("cache_hit", False) for r in ledger.rows] == [False, True]
        assert ledger.rows[0]["n_results"] == 1 and ledger.rows[0]["lane"] == "ACME"

    def test_a_failed_fetch_fails_open_and_is_ledgered_with_its_error(self):
        ledger = Ledger()

        def fetch(sym: str) -> dict[str, Any]:
            raise TimeoutError("slow")

        out = Quotes(fetch, ledger).get("WIDG")
        assert out == "WIDG: quote unavailable (TimeoutError) - try web_search for this one"
        assert isinstance(ledger.rows[0]["error"], TimeoutError)

    def test_a_priceless_meta_is_not_cached(self):
        calls: list[str] = []

        def fetch(sym: str) -> dict[str, Any]:
            calls.append(sym)
            return {}

        q = Quotes(fetch, Ledger())
        q.get("ABC")
        q.get("ABC")
        assert calls == ["ABC", "ABC"]

    def test_symbols_are_filtered_capped_and_joined_in_order(self):
        q = Quotes(lambda s: {"regularMarketPrice": 1.0, "symbol": s}, Ledger())
        assert q.get("$$$; ,, @@") == "no valid ticker symbols provided"
        syms = ",".join(f"S{i}" for i in range(MAX_SYMBOLS + 3))
        lines = q.get(syms).splitlines()
        assert len(lines) == MAX_SYMBOLS and lines[0].startswith("S0 ") and lines[-1].startswith(f"S{MAX_SYMBOLS - 1} ")
