"""Vendor adapters shipped with market-ports. Each is a plugin in the built-in roster (`registry.BUILTINS`).

| plugin | provider(s) | capabilities | extra |
|---|---|---|---|
| `tradier` | `tradier` | quotes, expirations, option chains, intraday / daily bars, market-events stream | `ws` (stream) |
| `yfinance` | `yfinance` | `BARS_DAILY`, `BARS_INTRADAY` (+ corporate actions, instrument status) | `yfinance` |
| `fred` | `fred` (key), `fred_graph` (keyless) | `SERIES_OBSERVATIONS`, `SERIES_VINTAGES`, `RELEASE_DATES` (`fred`) | none |
| `cboe` | `cboe` | `BARS_DAILY` (index history files) | none |
| `ssga` | `ssga` | `FUND_HOLDINGS` | `ssga` |
| `forexfactory` | `forexfactory` | `ECONOMIC_CALENDAR` | none |
| `atlantafed` | `atlantafed` | `RATE_PROBABILITIES` (the probability-tracker history workbook) | `atlantafed` |
| `financedatabase` | `financedatabase` | `INSTRUMENTS` (reference definitions, six asset classes) | `reference` |

A vendor library (yfinance, openpyxl, websockets, financedatabase) is imported when its adapter first uses it, never
at import time, so the registry loads every plugin on a core-only install and a missing extra
surfaces as an `ImportError` naming the extra.
"""

__all__: list[str] = []
