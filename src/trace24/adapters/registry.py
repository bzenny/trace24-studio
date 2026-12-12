"""Central Source Register exposing verified costs, rate limits, and redistribution terms (§5)."""

from __future__ import annotations

from typing import Any

from trace24.adapters.base import SourceSpec
from trace24.adapters.crypto import (
    CoinbaseCryptoAdapter,
    CoinGeckoCryptoAdapter,
    HyperliquidDerivativesAdapter,
)
from trace24.adapters.equities import FinnhubEquityAdapter, StooqEquityAdapter
from trace24.adapters.news import (
    CnbcRssAdapter,
    CoinDeskRssAdapter,
    FederalReserveRssAdapter,
    SecEdgarAdapter,
)
from trace24.adapters.public_accounts import (
    BlueskyTargetAccountAdapter,
    GitHubReleasesAdapter,
)

ALL_SOURCE_SPECS: list[SourceSpec] = [
    StooqEquityAdapter.spec,
    FinnhubEquityAdapter.spec,
    CoinGeckoCryptoAdapter.spec,
    CoinbaseCryptoAdapter.spec,
    HyperliquidDerivativesAdapter.spec,
    SecEdgarAdapter.spec,
    FederalReserveRssAdapter.spec,
    CoinDeskRssAdapter.spec,
    CnbcRssAdapter.spec,
    BlueskyTargetAccountAdapter.spec,
    GitHubReleasesAdapter.spec,
]


def get_source_register() -> list[dict[str, Any]]:
    """Return full verified source register as JSON-serializable dicts."""
    return [s.to_dict() for s in ALL_SOURCE_SPECS]


def get_redistribution_map() -> dict[str, bool]:
    """Return {source_id: redistribution_allowed} map for §5 feed redaction."""
    return {s.source_id: s.redistribution_allowed for s in ALL_SOURCE_SPECS}
