"""The contract kit every adapter runs, public or private.

- `ContractCase` / `load_cases`: a recorded vendor payload, the query it answered, and the rows
  the adapter must produce from it (or the contract violation it must raise).
- `check_case` / `check_cases`: run a fetcher's pure `transform` over each case and compare.
- `replay_client`: an `httpx.AsyncClient` that answers from recorded payloads, for testing a
  fetcher's `extract` (and a whole fallback chain) without a network.
"""

from market_ports.testing.contract import ContractCase, check_case, check_cases, load_cases, write_cases
from market_ports.testing.replay import Recorded, replay_client, replay_transport

__all__ = [
    "ContractCase",
    "Recorded",
    "check_case",
    "check_cases",
    "load_cases",
    "replay_client",
    "replay_transport",
    "write_cases",
]
