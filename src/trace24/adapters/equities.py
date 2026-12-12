"""Equity market data adapters: Stooq CSV (keyless) + optional Finnhub / Polygon free-key adapters."""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime, timedelta
from typing import Any

from trace24.adapters.base import BaseSourceAdapter, SourceSpec
from trace24.indicators import compute_equity_indicators_from_bars
from trace24.time_utils import UTC, get_market_session_status, to_iso, utc_now


class StooqEquityAdapter(BaseSourceAdapter):
    """Stooq daily CSV endpoint for US equities & ETFs (personal/research use; no redistribution)."""

    spec = SourceSpec(
        source_id="stooq_equities",
        name="Stooq Daily CSV",
        category="equity",
        reliability_tier="secondary",
        freshness_limit_minutes=2880,  # EOD feed (up to 48h/weekend adjusted)
        rate_limit_rps=1.5,
        rate_limit_description="Polite 1.5 req/s; subject to Stooq daily IP hit cap",
        cost="Free (no API key)",
        licence_terms="Personal, educational, and non-commercial research only; NO redistribution.",
        redistribution_allowed=False,
        attribution_required=False,
        homepage_url="https://stooq.com/",
    )

    def fetch_universe(
        self,
        universe: list[dict[str, str]],
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref = now or utc_now()
        snapshots: list[dict[str, Any]] = []
        errors: list[str] = []

        # On-demand 200-day lookback window (computed in memory, NEVER persisted per §3)
        d2 = ref.strftime("%Y%m%d")
        d1 = (ref - timedelta(days=320)).strftime("%Y%m%d")

        for item in universe:
            ticker = item["ticker"].upper()
            stooq_sym = item.get("stooq") or f"{ticker.lower()}.us"
            url = f"https://stooq.com/q/d/l/?s={stooq_sym}&d1={d1}&d2={d2}&i=d"
            try:
                csv_text = self._http_get(url, cache_ttl_minutes=60)
                if "<html" in csv_text[:200].lower() or "verify your browser" in csv_text.lower():
                    raise RuntimeError(
                        "Stooq returned an HTML anti-bot JS challenge (TRACE24 does not bypass anti-bot gates). "
                        "Configure an official free FINNHUB_API_KEY or POLYGON_API_KEY for licensed equity data."
                    )
                bars = self._parse_stooq_csv(csv_text)
                if not bars:
                    errors.append(f"{ticker}: no OHLCV rows returned")
                    continue
                latest = bars[-1]
                indicators = compute_equity_indicators_from_bars(bars)
                # Raw historical bars are dropped after computing indicators (§3 lookback rule)
                session = get_market_session_status("equity", now=ref)
                snap = {
                    "ticker": ticker,
                    "asset_name": item.get("name", ticker),
                    "asset_class": "equity",
                    "venue": item.get("venue", "US Exchange"),
                    "source_id": self.spec.source_id,
                    "source_url": f"https://stooq.com/q/?s={stooq_sym}",
                    "source_title": f"Stooq EOD OHLCV for {ticker}",
                    "reliability_tier": self.spec.reliability_tier,
                    "redistribution_allowed": self.spec.redistribution_allowed,
                    "price": latest["close"],
                    "currency": "USD",
                    "change_24h_pct": indicators.get("return_1d_pct"),
                    "volume_24h_usd": indicators.get("latest_dollar_volume_usd"),
                    "avg_daily_value_usd": indicators.get("avg_20d_dollar_volume_usd"),
                    "market_cap_usd": None,
                    "market_cap_missing_reason": "Stooq CSV does not include shares outstanding / market cap.",
                    "data_as_of": latest["timestamp"],
                    "retrieved_at": to_iso(ref),
                    "session_status": session["session_status"],
                    "freshness_limit_minutes": self.spec.freshness_limit_minutes,
                    "indicators": indicators,
                }
                snapshots.append(snap)
            except RuntimeError:
                raise
            except Exception as exc:
                errors.append(f"{ticker}: {type(exc).__name__}: {exc}")

        return {
            "item_count": len(snapshots),
            "snapshots": snapshots,
            "events": [],
            "partial_errors": errors,
        }

    @staticmethod
    def _parse_stooq_csv(csv_text: str) -> list[dict[str, Any]]:
        if not csv_text or "Exceeded the daily hits limit" in csv_text:
            return []
        reader = csv.DictReader(io.StringIO(csv_text.strip()))
        bars: list[dict[str, Any]] = []
        for row in reader:
            d_str = (row.get("Date") or "").strip()
            if not d_str or d_str == "No data":
                continue
            try:
                close = float(row["Close"])
                open_p = float(row["Open"])
                high = float(row["High"])
                low = float(row["Low"])
                vol = float(row.get("Volume") or 0.0)
                # EOD US equity close at 20:00 UTC (16:00 EDT approximation)
                dt = datetime.strptime(d_str, "%Y-%m-%d").replace(hour=20, minute=0, tzinfo=UTC)
                bars.append(
                    {
                        "date": d_str,
                        "timestamp": to_iso(dt),
                        "open": open_p,
                        "high": high,
                        "low": low,
                        "close": close,
                        "volume": vol,
                    }
                )
            except (ValueError, KeyError, TypeError):
                continue
        bars.sort(key=lambda b: b["date"])
        return bars


class FinnhubEquityAdapter(BaseSourceAdapter):
    """Optional official Finnhub free-tier adapter (requires FINNHUB_API_KEY env var)."""

    spec = SourceSpec(
        source_id="finnhub_equities",
        name="Finnhub Free Equity API",
        category="equity",
        reliability_tier="primary",
        freshness_limit_minutes=60,
        rate_limit_rps=0.9,
        rate_limit_description="60 req/min (30 req/s burst) on free tier",
        cost="Free tier (API key required)",
        licence_terms="Personal & development use only; NO commercial use or raw redistribution.",
        redistribution_allowed=False,
        attribution_required=False,
        homepage_url="https://finnhub.io/",
    )

    def fetch_quotes(self, universe: list[dict[str, str]], now: datetime | None = None) -> dict[str, Any]:
        api_key = os.getenv("FINNHUB_API_KEY", "").strip()
        if not api_key:
            return {"item_count": 0, "snapshots": [], "events": [], "note": "FINNHUB_API_KEY not configured"}
        ref = now or utc_now()
        snapshots: list[dict[str, Any]] = []
        for item in universe:
            ticker = item["ticker"].upper()
            url = f"https://finnhub.io/api/v1/quote?symbol={ticker}&token={api_key}"
            raw = self._http_get(url, cache_ttl_minutes=5)
            data = json.loads(raw)
            price = data.get("c")
            ts = data.get("t")
            if not price or not ts:
                continue
            as_of = datetime.fromtimestamp(int(ts), tz=UTC)
            session = get_market_session_status("equity", now=ref)
            snapshots.append(
                {
                    "ticker": ticker,
                    "asset_name": item.get("name", ticker),
                    "asset_class": "equity",
                    "venue": item.get("venue", "US Exchange"),
                    "source_id": self.spec.source_id,
                    "source_url": f"https://finnhub.io/api/v1/quote?symbol={ticker}",
                    "source_title": f"Finnhub Quote for {ticker}",
                    "reliability_tier": self.spec.reliability_tier,
                    "redistribution_allowed": False,
                    "price": float(price),
                    "currency": "USD",
                    "change_24h_pct": float(data.get("dp")) if data.get("dp") is not None else None,
                    "volume_24h_usd": None,
                    "avg_daily_value_usd": None,
                    "market_cap_usd": None,
                    "data_as_of": to_iso(as_of),
                    "retrieved_at": to_iso(ref),
                    "session_status": session["session_status"],
                    "freshness_limit_minutes": self.spec.freshness_limit_minutes,
                    "indicators": {"prev_close": data.get("pc"), "day_high": data.get("h"), "day_low": data.get("l")},
                }
            )
        return {"item_count": len(snapshots), "snapshots": snapshots, "events": []}
