"""Cryptocurrency adapters: CoinGecko (top-N), Coinbase Exchange (spot stats/lookback), Hyperliquid (funding/OI)."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from trace24.adapters.base import BaseSourceAdapter, SourceSpec
from trace24.indicators import compute_crypto_indicators
from trace24.time_utils import UTC, parse_iso, to_iso, utc_now

# Known launch years for major top-50 crypto assets to enforce min_token_age_days when API omits genesis_date
KNOWN_CRYPTO_LAUNCH_YEARS: dict[str, int] = {
    "BTC": 2009, "ETH": 2015, "USDT": 2014, "XRP": 2013, "BNB": 2017, "SOL": 2020,
    "USDC": 2018, "DOGE": 2013, "ADA": 2017, "TRX": 2017, "AVAX": 2020, "LINK": 2017,
    "TON": 2021, "XLM": 2014, "SHIB": 2020, "SUI": 2023, "HBAR": 2019, "BCH": 2017,
    "DOT": 2020, "LTC": 2011, "UNI": 2020, "NEAR": 2020, "AAVE": 2020, "ICP": 2021,
    "APT": 2022, "PEPE": 2023, "ETC": 2016, "XMR": 2014, "RNDR": 2020, "ARB": 2023,
    "OP": 2022, "FIL": 2020, "ATOM": 2019, "MKR": 2017, "VET": 2018, "ALGO": 2019,
    "HYPE": 2024, "ENA": 2024, "TAO": 2023, "INJ": 2020, "STX": 2019, "IMX": 2021,
}

# Stablecoins excluded from directional opportunity screening by default (kept for context only)
STABLECOIN_TICKERS = {"USDT", "USDC", "DAI", "USDS", "FDUSD", "TUSD", "USDE", "PYUSD", "BUSD", "USD1"}


class CoinGeckoCryptoAdapter(BaseSourceAdapter):
    """CoinGecko top-N market data (free Demo key or keyless public endpoint; no redistribution)."""

    spec = SourceSpec(
        source_id="coingecko_crypto",
        name="CoinGecko Free Demo API",
        category="crypto",
        reliability_tier="secondary",
        freshness_limit_minutes=90,
        rate_limit_rps=0.2,
        rate_limit_description="Demo key: 100 req/min & 10k/mo; keyless public: ~5-15 req/min",
        cost="Free (optional Demo API key)",
        licence_terms="Non-commercial personal use only; NO redistribution of raw data; UI attribution required.",
        redistribution_allowed=False,
        attribution_required=True,
        attribution_text="Data provided by CoinGecko (https://www.coingecko.com/)",
        homepage_url="https://www.coingecko.com/en/api",
    )

    def fetch_top_markets(self, top_n: int = 50, now: datetime | None = None) -> dict[str, Any]:
        ref = now or utc_now()
        per_page = min(max(10, int(top_n)), 100)
        url = (
            "https://api.coingecko.com/api/v3/coins/markets"
            f"?vs_currency=usd&order=market_cap_desc&per_page={per_page}&page=1"
            "&sparkline=false&price_change_percentage=24h,7d"
        )
        headers: dict[str, str] = {}
        demo_key = os.getenv("COINGECKO_DEMO_API_KEY", "").strip()
        if demo_key:
            headers["x-cg-demo-api-key"] = demo_key

        raw = self._http_get(url, headers=headers, cache_ttl_minutes=15)
        rows = json.loads(raw)
        if not isinstance(rows, list):
            return {"item_count": 0, "snapshots": [], "events": [], "error": "Unexpected CoinGecko payload"}

        snapshots: list[dict[str, Any]] = []
        for coin in rows:
            ticker = str(coin.get("symbol") or "").upper()
            if not ticker or ticker in STABLECOIN_TICKERS:
                continue
            price = coin.get("current_price")
            if price is None or float(price) <= 0:
                continue
            as_of_dt = parse_iso(coin.get("last_updated")) or ref
            high_24h = coin.get("high_24h")
            low_24h = coin.get("low_24h")
            chg_24h = coin.get("price_change_percentage_24h_in_currency")
            if chg_24h is None:
                chg_24h = coin.get("price_change_percentage_24h")
            chg_7d = coin.get("price_change_percentage_7d_in_currency")
            vol_24h = float(coin.get("total_volume") or 0.0)
            mcap = float(coin.get("market_cap") or 0.0)

            token_age_days = self._estimate_token_age_days(ticker, coin.get("atl_date"), ref)
            indicators = compute_crypto_indicators(
                price=float(price),
                high_24h=float(high_24h) if high_24h else None,
                low_24h=float(low_24h) if low_24h else None,
                change_24h_pct=float(chg_24h) if chg_24h is not None else None,
                change_7d_pct=float(chg_7d) if chg_7d is not None else None,
                volume_24h_usd=vol_24h,
                market_cap_usd=mcap,
                ath_change_pct=float(coin["ath_change_percentage"]) if coin.get("ath_change_percentage") is not None else None,
            )
            indicators["token_age_days"] = token_age_days
            indicators["coingecko_id"] = coin.get("id")
            indicators["market_cap_rank"] = coin.get("market_cap_rank")

            snapshots.append(
                {
                    "ticker": ticker,
                    "asset_name": str(coin.get("name") or ticker),
                    "asset_class": "crypto",
                    "venue": "CoinGecko Aggregated Spot",
                    "source_id": self.spec.source_id,
                    "source_url": f"https://www.coingecko.com/en/coins/{coin.get('id', ticker.lower())}",
                    "source_title": f"CoinGecko 24h Market Data for {coin.get('name', ticker)} ({ticker})",
                    "reliability_tier": self.spec.reliability_tier,
                    "redistribution_allowed": self.spec.redistribution_allowed,
                    "price": float(price),
                    "currency": "USD",
                    "change_24h_pct": round(float(chg_24h), 2) if chg_24h is not None else None,
                    "volume_24h_usd": vol_24h,
                    "market_cap_usd": mcap if mcap > 0 else None,
                    "token_age_days": token_age_days,
                    "data_as_of": to_iso(as_of_dt),
                    "retrieved_at": to_iso(ref),
                    "session_status": "continuous",
                    "freshness_limit_minutes": self.spec.freshness_limit_minutes,
                    "indicators": indicators,
                }
            )

        return {"item_count": len(snapshots), "snapshots": snapshots, "events": []}

    @staticmethod
    def _estimate_token_age_days(ticker: str, atl_date: str | None, ref: datetime) -> int | None:
        if ticker in KNOWN_CRYPTO_LAUNCH_YEARS:
            launch = datetime(KNOWN_CRYPTO_LAUNCH_YEARS[ticker], 1, 1, tzinfo=UTC)
            return max(1, (ref - launch).days)
        if atl_date:
            dt = parse_iso(atl_date)
            if dt:
                return max(1, (ref - dt).days)
        return None


class CoinbaseCryptoAdapter(BaseSourceAdapter):
    """Coinbase Exchange Public API for spot 24h verification stats (no redistribution)."""

    spec = SourceSpec(
        source_id="coinbase_spot",
        name="Coinbase Exchange Public API",
        category="crypto",
        reliability_tier="primary",
        freshness_limit_minutes=60,
        rate_limit_rps=5.0,
        rate_limit_description="10 req/s per IP (burst 15); throttled politely at 5 req/s",
        cost="Free (no API key)",
        licence_terms="Personal/internal use only; NO third-party redistribution of raw or derived feeds.",
        redistribution_allowed=False,
        attribution_required=False,
        homepage_url="https://docs.cdp.coinbase.com/exchange/docs/welcome",
    )

    def fetch_spot_stats(self, tickers: list[str], now: datetime | None = None) -> dict[str, Any]:
        ref = now or utc_now()
        stats_by_ticker: dict[str, dict[str, Any]] = {}
        for ticker in tickers:
            sym = ticker.upper()
            pair = f"{sym}-USD"
            url = f"https://api.exchange.coinbase.com/products/{pair}/stats"
            try:
                raw = self._http_get(url, cache_ttl_minutes=10)
                data = json.loads(raw)
                last_p = float(data["last"])
                open_p = float(data["open"])
                vol_units = float(data["volume"])
                vol_30d_units = float(data.get("volume_30day") or 0.0)
                avg_daily_vol = vol_30d_units / 30.0 if vol_30d_units > 0 else None
                rel_vol = round(vol_units / avg_daily_vol, 2) if avg_daily_vol and avg_daily_vol > 0 else None
                stats_by_ticker[sym] = {
                    "venue": "Coinbase Exchange",
                    "source_id": self.spec.source_id,
                    "source_url": f"https://www.coinbase.com/advanced-trade/spot/{pair}",
                    "last": last_p,
                    "open_24h": open_p,
                    "high_24h": float(data["high"]),
                    "low_24h": float(data["low"]),
                    "volume_24h_usd": round(vol_units * last_p, 2),
                    "relative_volume_30d": rel_vol,
                    "change_24h_pct": round(((last_p - open_p) / open_p) * 100.0, 2) if open_p > 0 else None,
                    "retrieved_at": to_iso(ref),
                }
            except Exception:
                continue
        return {"item_count": len(stats_by_ticker), "spot_stats": stats_by_ticker, "snapshots": [], "events": []}


class HyperliquidDerivativesAdapter(BaseSourceAdapter):
    """Hyperliquid public /info endpoint for perpetual funding rates & open interest (free, keyless)."""

    spec = SourceSpec(
        source_id="hyperliquid_perps",
        name="Hyperliquid Public Perps API",
        category="crypto",
        reliability_tier="primary",
        freshness_limit_minutes=60,
        rate_limit_rps=2.0,
        rate_limit_description="1,200 weight/min per IP (single batch call)",
        cost="Free (no API key)",
        licence_terms="Public exchange read API; internal research use (non-redistributable raw values).",
        redistribution_allowed=False,
        attribution_required=False,
        homepage_url="https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api",
    )

    def fetch_funding_and_oi(self, now: datetime | None = None) -> dict[str, Any]:
        ref = now or utc_now()
        url = "https://api.hyperliquid.xyz/info"
        raw = self._http_post_json(url, {"type": "metaAndAssetCtxs"}, cache_ttl_minutes=10)
        parsed = json.loads(raw)
        if not isinstance(parsed, list) or len(parsed) < 2:
            return {"item_count": 0, "derivatives": {}, "snapshots": [], "events": []}

        universe = parsed[0].get("universe", [])
        ctxs = parsed[1]
        derivatives: dict[str, dict[str, Any]] = {}
        for meta, ctx in zip(universe, ctxs):
            coin = str(meta.get("name") or "").upper()
            if not coin:
                continue
            try:
                mark_px = float(ctx.get("markPx") or 0.0)
                oi_units = float(ctx.get("openInterest") or 0.0)
                funding_hourly = float(ctx.get("funding") or 0.0)
                derivatives[coin] = {
                    "funding_rate_1h": funding_hourly,
                    "funding_rate_annualized_pct": round(funding_hourly * 24 * 365 * 100.0, 2),
                    "open_interest_usd": round(oi_units * mark_px, 2),
                    "mark_price": mark_px,
                    "source_id": self.spec.source_id,
                    "source_url": "https://app.hyperliquid.xyz/trade/" + coin,
                    "retrieved_at": to_iso(ref),
                }
            except (TypeError, ValueError):
                continue

        return {"item_count": len(derivatives), "derivatives": derivatives, "snapshots": [], "events": []}
