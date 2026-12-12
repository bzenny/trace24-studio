"""TRACE24 7-Step Pipeline Orchestrator (§6) with Pre-Flight Budget Gate & Invalidation Engine."""

from __future__ import annotations

from datetime import datetime
from typing import Any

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
from trace24.ai_providers import resolve_ai_provider
from trace24.analysts import (
    BEARISH_CATALYST_WORDS,
    BULLISH_CATALYST_WORDS,
    run_catalyst_analyst,
    run_risk_analyst,
    run_technical_analyst,
)
from trace24.budget import AIBudgetController
from trace24.config import get_active_liquidity_floor
from trace24.indicators import compute_activity_score
from trace24.schema import SchemaValidationError, assert_valid_signal_record
from trace24.scoring import build_signal_record, rank_and_partition_signals
from trace24.security import MANDATORY_NOTICE
from trace24.storage import Trace24Storage
from trace24.time_utils import (
    DEFAULT_TIMEZONE,
    build_temporal_windows,
    local_date_str,
    parse_iso,
    to_iso,
    utc_now,
)


class Trace24Pipeline:
    """Executes steps 1-7: Ingest -> Normalize/Dedupe -> Screen -> Analyze -> Gate/Rank -> Validate -> Publish/Expire."""

    def __init__(self, cfg: dict[str, Any], storage: Trace24Storage) -> None:
        self.cfg = cfg
        self.storage = storage
        self.budget = AIBudgetController(cfg, storage)

    # ------------------------------------------------------------------
    # Step 1 & 2: Ingest, Normalize, Dedupe
    # ------------------------------------------------------------------
    def ingest_live_sources(self, now: datetime | None = None) -> dict[str, Any]:
        """Fetch all enabled free/authorized sources and store normalized items within 7-day TTL."""
        ref = now or utc_now()
        self.storage.purge_expired(now=ref)

        src_cfg = self.cfg.get("sources", {})
        mkt_cfg = self.cfg.get("markets", {})
        watchlist = {t.upper() for t in (self.cfg.get("watchlist") or []) if str(t).strip()}

        equity_universe = list(mkt_cfg.get("equity_universe") or [])
        if watchlist:
            filtered = [e for e in equity_universe if e["ticker"].upper() in watchlist]
            if filtered:
                equity_universe = filtered

        all_snapshots: list[dict[str, Any]] = []
        all_events: list[dict[str, Any]] = []
        source_reports: dict[str, Any] = {}

        # 1a. Equities
        if mkt_cfg.get("equities_enabled", True):
            eq_cfg = src_cfg.get("equities", {})
            if eq_cfg.get("stooq_enabled", True):
                adapter = StooqEquityAdapter(self.cfg, self.storage)
                res = adapter.run_with_health(adapter.fetch_universe, equity_universe, ref)
                all_snapshots.extend(res.get("snapshots", []))
                source_reports[adapter.spec.source_id] = {
                    "status": res["status"],
                    "item_count": res["item_count"],
                    "latency_ms": res["latency_ms"],
                    "error": res.get("error"),
                }
            if eq_cfg.get("finnhub_enabled", False):
                adapter = FinnhubEquityAdapter(self.cfg, self.storage)
                res = adapter.run_with_health(adapter.fetch_quotes, equity_universe, ref)
                source_reports[adapter.spec.source_id] = {
                    "status": res["status"],
                    "item_count": res["item_count"],
                    "latency_ms": res["latency_ms"],
                    "error": res.get("error"),
                }

        # 1b. Crypto (CoinGecko + Coinbase enrichment + Hyperliquid funding/OI)
        crypto_snaps: list[dict[str, Any]] = []
        if mkt_cfg.get("crypto_enabled", True):
            cr_cfg = src_cfg.get("crypto", {})
            if cr_cfg.get("coingecko_enabled", True):
                cg = CoinGeckoCryptoAdapter(self.cfg, self.storage)
                top_n = int(mkt_cfg.get("crypto_top_n", 50))
                res = cg.run_with_health(cg.fetch_top_markets, top_n, ref)
                crypto_snaps = list(res.get("snapshots", []))
                if watchlist:
                    wl_snaps = [s for s in crypto_snaps if s["ticker"].upper() in watchlist]
                    if wl_snaps:
                        crypto_snaps = wl_snaps
                source_reports[cg.spec.source_id] = {
                    "status": res["status"],
                    "item_count": res["item_count"],
                    "latency_ms": res["latency_ms"],
                    "error": res.get("error"),
                }

            if cr_cfg.get("coinbase_enabled", True) and crypto_snaps:
                cb = CoinbaseCryptoAdapter(self.cfg, self.storage)
                top_tickers = [s["ticker"] for s in crypto_snaps[:12]]
                res = cb.run_with_health(cb.fetch_spot_stats, top_tickers, ref)
                spot_map = res.get("spot_stats", {})
                for snap in crypto_snaps:
                    if snap["ticker"] in spot_map:
                        st = spot_map[snap["ticker"]]
                        snap["indicators"]["coinbase_last"] = st["last"]
                        snap["indicators"]["relative_volume"] = st.get("relative_volume_30d")
                source_reports[cb.spec.source_id] = {
                    "status": res["status"],
                    "item_count": res["item_count"],
                    "latency_ms": res["latency_ms"],
                    "error": res.get("error"),
                }

            if cr_cfg.get("hyperliquid_enabled", True) and crypto_snaps:
                hl = HyperliquidDerivativesAdapter(self.cfg, self.storage)
                res = hl.run_with_health(hl.fetch_funding_and_oi, ref)
                deriv_map = res.get("derivatives", {})
                for snap in crypto_snaps:
                    if snap["ticker"] in deriv_map:
                        dv = deriv_map[snap["ticker"]]
                        snap["indicators"]["funding_rate_1h"] = dv["funding_rate_1h"]
                        snap["indicators"]["funding_rate_annualized_pct"] = dv["funding_rate_annualized_pct"]
                        snap["indicators"]["open_interest_usd"] = dv["open_interest_usd"]
                source_reports[hl.spec.source_id] = {
                    "status": res["status"],
                    "item_count": res["item_count"],
                    "latency_ms": res["latency_ms"],
                    "error": res.get("error"),
                }

        all_snapshots.extend(crypto_snaps)
        known_tickers = {s["ticker"].upper() for s in all_snapshots} | {e["ticker"].upper() for e in equity_universe}

        # 1c. News & Filings
        news_cfg = src_cfg.get("news", {})
        news_adapters = []
        if news_cfg.get("sec_edgar_enabled", True):
            news_adapters.append(SecEdgarAdapter(self.cfg, self.storage))
        if news_cfg.get("federal_reserve_enabled", True):
            news_adapters.append(FederalReserveRssAdapter(self.cfg, self.storage))
        if news_cfg.get("coindesk_rss_enabled", True):
            news_adapters.append(CoinDeskRssAdapter(self.cfg, self.storage))
        if news_cfg.get("cnbc_rss_enabled", True):
            news_adapters.append(CnbcRssAdapter(self.cfg, self.storage))

        for na in news_adapters:
            res = na.run_with_health(na.fetch_events, list(known_tickers), 24, ref)
            all_events.extend(res.get("events", []))
            source_reports[na.spec.source_id] = {
                "status": res["status"],
                "item_count": res["item_count"],
                "latency_ms": res["latency_ms"],
                "error": res.get("error"),
            }

        # 1d. Target Public Accounts
        accounts = list(self.cfg.get("target_accounts") or [])
        acct_cfg = src_cfg.get("target_accounts", {})
        if accounts:
            if acct_cfg.get("bluesky_enabled", True):
                bs = BlueskyTargetAccountAdapter(self.cfg, self.storage)
                res = bs.run_with_health(bs.fetch_accounts, accounts, known_tickers, 24, ref)
                all_events.extend(res.get("events", []))
                source_reports[bs.spec.source_id] = {
                    "status": res["status"],
                    "item_count": res["item_count"],
                    "latency_ms": res["latency_ms"],
                    "error": res.get("error"),
                }
            if acct_cfg.get("github_releases_enabled", True):
                gh = GitHubReleasesAdapter(self.cfg, self.storage)
                res = gh.run_with_health(gh.fetch_accounts, accounts, known_tickers, 24, ref)
                all_events.extend(res.get("events", []))
                source_reports[gh.spec.source_id] = {
                    "status": res["status"],
                    "item_count": res["item_count"],
                    "latency_ms": res["latency_ms"],
                    "error": res.get("error"),
                }

        stored_snaps, inserted_events, dropped_dupes = self.persist_ingested_batch(all_snapshots, all_events, now=ref)
        return {
            "ingested_at": to_iso(ref),
            "snapshots_stored": stored_snaps,
            "events_inserted": inserted_events,
            "duplicates_dropped": dropped_dupes,
            "source_reports": source_reports,
            "snapshots": all_snapshots,
            "events": all_events,
        }

    def persist_ingested_batch(
        self,
        snapshots: list[dict[str, Any]],
        events: list[dict[str, Any]],
        now: datetime | None = None,
    ) -> tuple[int, int, int]:
        """Persist snapshots & normalized events, dropping duplicates already in the 7-day store."""
        ref = now or utc_now()
        snap_count = 0
        for snap in snapshots:
            self.storage.insert_market_snapshot(snap, now=ref)
            snap_count += 1

        inserted = 0
        dropped = 0
        for ev in events:
            if self.storage.event_exists(ev["dedupe_hash"]):
                dropped += 1
                continue
            ok = self.storage.insert_normalized_event(ev, now=ref)
            if ok:
                inserted += 1
            else:
                dropped += 1
        return snap_count, inserted, dropped

    # ------------------------------------------------------------------
    # Step 3: Deterministic Screening (liquidity floor + top 30 by activity)
    # ------------------------------------------------------------------
    def screen_candidates(
        self,
        snapshots: list[dict[str, Any]],
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Deterministically screen snapshots, attach 24h & 7d context, keep top 30 candidates."""
        ref = now or utc_now()
        windows = build_temporal_windows(ref)
        liquidity_floor = get_active_liquidity_floor(self.cfg)
        candidate_cap = int(self.cfg.get("screening", {}).get("candidate_cap", 30))
        watchlist = {t.upper() for t in (self.cfg.get("watchlist") or []) if str(t).strip()}

        events_24h_all = self.storage.list_events(since=windows.primary_start, limit=400)
        events_7d_all = self.storage.list_events(since=windows.context_start, limit=800)

        # Keep latest snapshot per ticker
        by_ticker: dict[str, dict[str, Any]] = {}
        for snap in snapshots:
            tk = snap["ticker"].upper()
            if watchlist and tk not in watchlist:
                continue
            by_ticker[tk] = snap

        screened: list[dict[str, Any]] = []
        filtered_out_liquidity: list[dict[str, Any]] = []

        for tk, snap in by_ticker.items():
            # Liquidity floor check during screening
            if snap["asset_class"] == "equity":
                liq = float(snap.get("avg_daily_value_usd") or snap.get("volume_24h_usd") or 0.0)
                min_liq = float(liquidity_floor["equity_min_avg_daily_value_usd"])
            else:
                liq = float(snap.get("volume_24h_usd") or 0.0)
                min_liq = float(liquidity_floor["crypto_min_24h_volume_usd"])

            ev_24 = [e for e in events_24h_all if (e.get("ticker") or "").upper() == tk]
            ev_7d = [e for e in events_7d_all if (e.get("ticker") or "").upper() == tk]
            acct_hits = sum(1 for e in ev_24 if e.get("event_type") in {"target_account_post", "protocol_release"})
            prior_snaps = len(self.storage.list_market_snapshots(ticker=tk, since=windows.context_start, limit=30))

            if liq < min_liq and not ev_24:
                filtered_out_liquidity.append({"ticker": tk, "liquidity_usd": liq, "floor_usd": min_liq})
                continue

            activity = compute_activity_score(snap, len(ev_24), acct_hits)
            screened.append(
                {
                    "ticker": tk,
                    "snapshot": snap,
                    "events_24h": ev_24,
                    "events_7d": ev_7d,
                    "prior_7d_snapshots": prior_snaps,
                    "activity_score": activity,
                }
            )

        screened.sort(key=lambda c: -c["activity_score"])
        top_candidates = screened[:candidate_cap]
        return {
            "liquidity_preset": liquidity_floor,
            "total_evaluated": len(by_ticker),
            "filtered_out_liquidity_count": len(filtered_out_liquidity),
            "candidates": top_candidates,
        }

    # ------------------------------------------------------------------
    # Contradicting Event Invalidation Check (§14)
    # ------------------------------------------------------------------
    def check_contradicting_events_for_active_signals(
        self,
        new_events: list[dict[str, Any]],
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Move any existing active signal to `Invalidated` when a contradicting primary/verified event arrives."""
        ref = now or utc_now()
        active_signals = self.storage.list_signals(feed_bucket="daily_brief", limit=100)
        invalidated: list[dict[str, Any]] = []

        for sig in active_signals:
            if sig.get("classification") == "Invalidated":
                continue
            sig_ticker = sig["asset"]["ticker"].upper()
            sig_pub = parse_iso(sig["published_at"])
            sig_dir = sig["direction"]

            for ev in new_events:
                if (ev.get("ticker") or "").upper() != sig_ticker:
                    continue
                ev_dt = parse_iso(ev.get("event_time"))
                if sig_pub and ev_dt and ev_dt <= sig_pub:
                    continue  # Only events after publication can invalidate an existing thesis
                if ev.get("reliability_tier") not in {"primary", "secondary"}:
                    continue

                blob = f"{ev.get('title', '')} {ev.get('summary', '')}".lower()
                is_bearish_shock = any(w in blob for w in BEARISH_CATALYST_WORDS)
                is_bullish_shock = any(w in blob for w in BULLISH_CATALYST_WORDS)
                is_retraction = any(w in blob for w in ("retract", "denied", "false report", "cancelled", "halted"))

                contradicts = (
                    is_retraction
                    or (sig_dir == "bullish" and is_bearish_shock)
                    or (sig_dir == "bearish" and is_bullish_shock)
                )
                if contradicts:
                    updated = self.storage.append_signal_revision(
                        signal_id=sig["id"],
                        reason=f"Contradicting {ev['reliability_tier']}-source event invalidated thesis: {ev['title']}",
                        new_classification="Invalidated",
                        new_feed_bucket="risk_alerts",
                        contradicting_evidence=f"INVALIDATING EVENT ({ev['source_id']}): {ev['title']}",
                        source_ref={
                            "title": ev["title"][:160],
                            "url": ev["url"],
                            "retrieved_at": ev.get("retrieved_at") or (to_iso(ref) or ""),
                            "source_id": ev["source_id"],
                            "tier": ev["reliability_tier"],
                        },
                        now=ref,
                    )
                    if updated:
                        invalidated.append(updated)
                    break
        return invalidated

    # ------------------------------------------------------------------
    # Steps 4-7: Analyze -> Gate/Rank -> Validate -> Publish & Expire
    # ------------------------------------------------------------------
    def run_analysis_and_publish(
        self,
        snapshots: list[dict[str, Any]],
        new_events: list[dict[str, Any]] | None = None,
        now: datetime | None = None,
        confirm_over_cap: bool = False,
        force_projected_cost_usd: float | None = None,
    ) -> dict[str, Any]:
        """Run Steps 3-7 with pre-flight Daily Cost Cap & 30% Single-Run Context Meter gate."""
        ref = now or utc_now()
        self.storage.purge_expired(now=ref)

        # Check existing signals for invalidating contradictions first
        invalidated_existing = self.check_contradicting_events_for_active_signals(new_events or [], now=ref)

        # Step 3: Screen deterministically
        screened = self.screen_candidates(snapshots, now=ref)
        candidates = screened["candidates"]
        liquidity_floor = screened["liquidity_preset"]

        # Resolve AI provider & run Pre-Flight Budget / 30% Context Meter Check
        ai_provider = resolve_ai_provider(self.cfg, self.budget)
        estimate = self.budget.estimate_pipeline_run(
            candidate_count=len(candidates),
            analysts_per_candidate=3,
            is_zero_cost_provider=ai_provider.is_zero_cost,
        )
        projected_cost = (
            float(force_projected_cost_usd)
            if force_projected_cost_usd is not None
            else float(estimate["estimated_cost_usd"])
        )
        preflight = self.budget.preflight_check(
            projected_run_cost_usd=projected_cost,
            projected_context_tokens=int(estimate["estimated_total_tokens"]),
            now=ref,
        )

        # Inform owner before moving if projected run exceeds 30% single-run cap or daily cap!
        if preflight.inform_before_moving and not confirm_over_cap:
            self.storage.log_event("WARN", "budget", f"Paused before AI step: {preflight.message}", now=ref)
            return {
                "status": "awaiting_budget_confirmation",
                "message": preflight.message,
                "budget_meter": preflight.to_dict(),
                "estimate": estimate,
                "candidate_count": len(candidates),
                "provider": ai_provider.provider_name,
                "invalidated_existing": [s["id"] for s in invalidated_existing],
            }

        # Step 4 & 5: Analyze each candidate with Technical, Catalyst, Risk analysts
        evaluated: list[dict[str, Any]] = []
        stopped_mid_run_reason: str | None = None
        validation_rejections: list[dict[str, Any]] = []

        for cand in candidates:
            # Mid-run cost guard
            per_cand_cost = (
                0.0
                if ai_provider.is_zero_cost
                else self.budget.estimate_call_cost_usd(2400 * 3, 750 * 3)
            )
            allowed, mid_snap = self.budget.can_spend_incremental(per_cand_cost, now=ref)
            if not allowed and not confirm_over_cap:
                stopped_mid_run_reason = mid_snap.message
                self.storage.log_event("WARN", "budget", stopped_mid_run_reason, now=ref)
                break

            tech_out = run_technical_analyst(cand, ai_provider)
            cat_out = run_catalyst_analyst(cand, ai_provider)
            risk_out = run_risk_analyst(cand, liquidity_floor, tech_out, cat_out, ai_provider, now=ref)

            built = build_signal_record(cand, tech_out, cat_out, risk_out, self.cfg, now=ref)

            # Step 6: Strict §10 schema validation — reject invalid records
            try:
                assert_valid_signal_record(built["record"], require_sources=True)
                evaluated.append(built)
            except SchemaValidationError as exc:
                validation_rejections.append(
                    {"ticker": cand["ticker"], "errors": exc.errors}
                )
                self.storage.log_event("WARN", "schema", f"Rejected {cand['ticker']}: {exc}", now=ref)

        ranked = rank_and_partition_signals(evaluated, self.cfg)

        # Persist published Daily Brief targets & Risk Alerts
        for rec in ranked["published_targets"]:
            self.storage.save_signal(rec, feed_bucket="daily_brief")
        for rec in ranked["risk_alerts"]:
            self.storage.save_signal(rec, feed_bucket="risk_alerts")

        # Include newly invalidated signals in risk alerts view
        all_risk_alerts = list(ranked["risk_alerts"])
        existing_ids = {r["id"] for r in all_risk_alerts}
        for inv in invalidated_existing:
            if inv["id"] not in existing_ids:
                all_risk_alerts.append(inv)

        # Step 7: Build & persist Daily Brief + expire records > 7 days
        tz_name = str(self.cfg.get("timezone", DEFAULT_TIMEZONE))
        day_key = local_date_str(ref, tz_name)
        agg_stats = self.storage.get_aggregate_evaluation_stats()
        market_context = self._build_two_line_market_context(snapshots, ref)

        final_meter = self.budget.preflight_check(
            projected_run_cost_usd=self.budget.current_run_spent_usd,
            projected_context_tokens=self.budget.current_run_tokens,
            now=ref,
        )

        brief = {
            "brief_id": f"brief-{day_key}",
            "date_key": day_key,
            "generated_at": to_iso(ref),
            "timezone": tz_name,
            "liquidity_preset": liquidity_floor["label"],
            "ai_provider": ai_provider.provider_name,
            "ai_is_llm": ai_provider.is_llm,
            "market_context": market_context,
            "yesterday_results": agg_stats,
            "targets": ranked["published_targets"],
            "risk_alerts": all_risk_alerts,
            "no_strong_signals": ranked["no_strong_signals"],
            "no_signal_reason": ranked["no_signal_reason"],
            "gated_out_count": len(ranked["gated_out"]),
            "gated_out_sample": ranked["gated_out"][:10],
            "validation_rejections": validation_rejections,
            "stopped_mid_run_reason": stopped_mid_run_reason,
            "budget_meter": final_meter.to_dict(),
            "notice": MANDATORY_NOTICE,
        }
        self.storage.save_daily_brief(brief, now=ref)
        purge_report = self.storage.purge_expired(now=ref)

        return {
            "status": "completed" if not stopped_mid_run_reason else "stopped_at_budget_cap",
            "brief": brief,
            "purge_report": purge_report,
            "budget_meter": final_meter.to_dict(),
            "invalidated_existing": [s["id"] for s in invalidated_existing],
        }

    def run_full_cycle(
        self,
        now: datetime | None = None,
        confirm_over_cap: bool = False,
    ) -> dict[str, Any]:
        """Run complete Steps 1-7 end-to-end against live sources."""
        ref = now or utc_now()
        ingest_res = self.ingest_live_sources(now=ref)
        pub_res = self.run_analysis_and_publish(
            snapshots=ingest_res["snapshots"],
            new_events=ingest_res["events"],
            now=ref,
            confirm_over_cap=confirm_over_cap,
        )
        return {
            "ingest": {
                "ingested_at": ingest_res["ingested_at"],
                "snapshots_stored": ingest_res["snapshots_stored"],
                "events_inserted": ingest_res["events_inserted"],
                "duplicates_dropped": ingest_res["duplicates_dropped"],
                "source_reports": ingest_res["source_reports"],
            },
            **pub_res,
        }

    @staticmethod
    def _build_two_line_market_context(snapshots: list[dict[str, Any]], ref: datetime) -> list[str]:
        eq_snaps = [s for s in snapshots if s.get("asset_class") == "equity" and s.get("change_24h_pct") is not None]
        cr_snaps = [s for s in snapshots if s.get("asset_class") == "crypto" and s.get("change_24h_pct") is not None]

        if eq_snaps:
            eq_avg = sum(float(s["change_24h_pct"]) for s in eq_snaps) / len(eq_snaps)
            spy = next((s for s in eq_snaps if s["ticker"] == "SPY"), None)
            spy_str = f"SPY {spy['change_24h_pct']:+.2f}%" if spy else f"avg {eq_avg:+.2f}%"
            line1 = f"Equities ({len(eq_snaps)} tracked, session={eq_snaps[0].get('session_status')}): {spy_str}; universe avg {eq_avg:+.2f}%."
        else:
            line1 = "Equities: no equity snapshots available in this window."

        if cr_snaps:
            cr_avg = sum(float(s["change_24h_pct"]) for s in cr_snaps) / len(cr_snaps)
            btc = next((s for s in cr_snaps if s["ticker"] == "BTC"), None)
            btc_str = f"BTC {btc['change_24h_pct']:+.2f}%" if btc else f"avg {cr_avg:+.2f}%"
            line2 = f"Crypto 24/7 ({len(cr_snaps)} tracked): {btc_str}; top-universe avg {cr_avg:+.2f}% as of {to_iso(ref)}."
        else:
            line2 = "Crypto: no cryptocurrency snapshots available in this window."

        return [line1, line2]
