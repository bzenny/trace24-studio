"""Forward Signal Evaluation Engine (§12) — zero look-ahead bias, immutable theses, aggregate stats."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from trace24.storage import Trace24Storage
from trace24.time_utils import parse_iso, to_iso, trading_sessions_elapsed, utc_now

EQUITY_HORIZON_SESSIONS = (1, 3, 5)
CRYPTO_HORIZON_HOURS = (24, 72, 120)


class SignalEvaluator:
    """Evaluates published signals strictly forward using only post-publication market snapshots."""

    def __init__(self, storage: Trace24Storage) -> None:
        self.storage = storage

    def evaluate_all_signals(self, now: datetime | None = None) -> dict[str, Any]:
        """Score all pending/active signals within the 7-day window without future-data leakage."""
        ref = now or utc_now()
        signals = self.storage.list_signals(limit=200)

        scored_records: list[dict[str, Any]] = []
        expired_count = 0
        invalidated_count = 0
        direction_hits = 0
        scored_signal_ids: set[str] = set()
        rel_returns: list[float] = []
        mfes: list[float] = []
        maes: list[float] = []

        for sig in signals:
            sig_id = sig["id"]
            if sig.get("classification") == "Invalidated":
                invalidated_count += 1

            pub_dt = parse_iso(sig["published_at"])
            exp_dt = parse_iso(sig["expires_at"])
            if not pub_dt or not exp_dt:
                continue

            ref_price = (sig.get("reference_price") or {}).get("value")
            if ref_price is None or float(ref_price) <= 0:
                continue
            ref_price = float(ref_price)

            asset_class = sig["asset"]["class"]
            ticker = sig["asset"]["ticker"].upper()
            benchmark_ticker = "SPY" if asset_class == "equity" else "BTC"

            # STRICT ZERO LOOK-AHEAD: query ONLY snapshots with data_as_of > published_at
            # and <= evaluation reference time `ref`!
            post_snaps = [
                s for s in self.storage.list_market_snapshots(ticker=ticker, after_strict=pub_dt, limit=200)
                if (parse_iso(s["data_as_of"]) or ref) <= ref
            ]
            bench_snaps_all = [
                s for s in self.storage.list_market_snapshots(ticker=benchmark_ticker, since=pub_dt - timedelta(hours=24), limit=200)
                if (parse_iso(s["data_as_of"]) or ref) <= ref
            ]
            # Benchmark baseline must be <= published_at (never future data)
            bench_base_snaps = [s for s in bench_snaps_all if (parse_iso(s["data_as_of"]) or ref) <= pub_dt and s.get("price")]
            bench_base = float(bench_base_snaps[-1]["price"]) if bench_base_snaps else None

            horizons_reached = self._evaluate_horizons_for_signal(
                sig=sig,
                pub_dt=pub_dt,
                exp_dt=exp_dt,
                ref=ref,
                ref_price=ref_price,
                post_snaps=post_snaps,
                bench_ticker=benchmark_ticker,
                bench_base=bench_base,
                bench_snaps_post=[s for s in bench_snaps_all if (parse_iso(s["data_as_of"]) or ref) > pub_dt],
            )

            any_scored = False
            for ev in horizons_reached:
                self.storage.save_signal_evaluation(ev, now=ref)
                scored_records.append(ev)
                if ev["status"] == "scored":
                    any_scored = True
                    scored_signal_ids.add(sig_id)
                    if ev.get("direction_correct") is True:
                        direction_hits += 1
                    if ev.get("relative_return_pct") is not None:
                        rel_returns.append(float(ev["relative_return_pct"]))
                    if ev.get("mfe_pct") is not None:
                        mfes.append(float(ev["mfe_pct"]))
                    if ev.get("mae_pct") is not None:
                        maes.append(float(ev["mae_pct"]))

            if any_scored:
                self.storage.update_signal_evaluation_status(sig_id, "scored")
            elif ref >= exp_dt:
                # Signal expired before any horizon could be scored (§12)
                self.storage.update_signal_evaluation_status(sig_id, "expired")
                expired_count += 1

        # Persist ONLY aggregate counts & rates to persistent.db (zero market data per §4)
        total_scored_evals = sum(1 for e in scored_records if e["status"] == "scored")
        agg = {
            "total_signals": len(signals),
            "scored_signals": total_scored_evals,
            "expired_signals": expired_count,
            "invalidated_signals": invalidated_count,
            "direction_hits": direction_hits,
            "avg_relative_return_pct": round(sum(rel_returns) / len(rel_returns), 2) if rel_returns else 0.0,
            "avg_mfe_pct": round(sum(mfes) / len(mfes), 2) if mfes else 0.0,
            "avg_mae_pct": round(sum(maes) / len(maes), 2) if maes else 0.0,
        }
        self.storage.update_aggregate_evaluation_stats(agg, stat_key="overall")

        # Propose weight adjustment only as a proposal for owner approval — never applied silently (§12)
        proposal = self._propose_weight_review(agg)
        return {
            "evaluated_at": to_iso(ref),
            "label": "Hypothetical forward evaluation — not actual trading returns (§12).",
            "evaluations": scored_records,
            "aggregate": self.storage.get_aggregate_evaluation_stats("overall"),
            "weight_proposal": proposal,
        }

    def _evaluate_horizons_for_signal(
        self,
        sig: dict[str, Any],
        pub_dt: datetime,
        exp_dt: datetime,
        ref: datetime,
        ref_price: float,
        post_snaps: list[dict[str, Any]],
        bench_ticker: str,
        bench_base: float | None,
        bench_snaps_post: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        asset_class = sig["asset"]["class"]
        direction = sig["direction"]
        results: list[dict[str, Any]] = []

        if asset_class == "equity":
            horizons = [(f"{n}d_session", n) for n in EQUITY_HORIZON_SESSIONS]
        else:
            horizons = [(f"{h}h", h) for h in CRYPTO_HORIZON_HOURS]

        for label, target in horizons:
            if asset_class == "equity":
                reached = trading_sessions_elapsed(pub_dt, ref) >= target
                horizon_snaps = [
                    s for s in post_snaps
                    if trading_sessions_elapsed(pub_dt, parse_iso(s["data_as_of"]) or pub_dt) <= target
                    and s.get("price") is not None
                ]
                at_or_after = [
                    s for s in post_snaps
                    if trading_sessions_elapsed(pub_dt, parse_iso(s["data_as_of"]) or pub_dt) >= target
                    and s.get("price") is not None
                ]
            else:
                target_dt = pub_dt + timedelta(hours=target)
                reached = ref >= target_dt
                horizon_snaps = [
                    s for s in post_snaps
                    if (parse_iso(s["data_as_of"]) or pub_dt) <= target_dt
                    and s.get("price") is not None
                ]
                at_or_after = [
                    s for s in post_snaps
                    if (parse_iso(s["data_as_of"]) or pub_dt) >= target_dt
                    and s.get("price") is not None
                ]

            if not reached:
                if ref >= exp_dt:
                    results.append(
                        {
                            "eval_id": f"{sig['id']}:{label}",
                            "signal_id": sig["id"],
                            "horizon_label": label,
                            "evaluated_at": to_iso(ref),
                            "reference_price": ref_price,
                            "observed_price": None,
                            "asset_return_pct": None,
                            "benchmark_ticker": bench_ticker,
                            "benchmark_return_pct": None,
                            "relative_return_pct": None,
                            "mfe_pct": None,
                            "mae_pct": None,
                            "direction_correct": None,
                            "status": "expired",
                            "details": {"reason": "Signal expired before horizon was reached (§12)."},
                        }
                    )
                continue

            if not at_or_after and not horizon_snaps:
                continue

            obs_snap = at_or_after[0] if at_or_after else horizon_snaps[-1]
            obs_price = float(obs_snap["price"])
            obs_dt = parse_iso(obs_snap["data_as_of"]) or ref

            # Guardrail assertion: strictly no future-data leakage
            if obs_dt <= pub_dt:
                continue

            raw_ret_pct = round(((obs_price - ref_price) / ref_price) * 100.0, 2)

            # Excursion path (best & worst move after publication up to horizon)
            path_prices = [float(s["price"]) for s in (horizon_snaps or [obs_snap]) if s.get("price")]
            if obs_price not in path_prices:
                path_prices.append(obs_price)
            pct_moves = [((p - ref_price) / ref_price) * 100.0 for p in path_prices]

            if direction == "bearish":
                mfe = round(max(-m for m in pct_moves), 2)
                mae = round(min(-m for m in pct_moves), 2)
                dir_correct = raw_ret_pct < 0
            elif direction == "bullish":
                mfe = round(max(pct_moves), 2)
                mae = round(min(pct_moves), 2)
                dir_correct = raw_ret_pct > 0
            else:
                # neutral-volatile: favorable is magnitude expansion
                mfe = round(max(abs(m) for m in pct_moves), 2)
                mae = round(-min(abs(m) for m in pct_moves), 2)
                dir_correct = abs(raw_ret_pct) >= 2.0

            bench_ret = None
            rel_ret = None
            if bench_base and bench_base > 0 and bench_snaps_post:
                b_match = [
                    b for b in bench_snaps_post
                    if (parse_iso(b["data_as_of"]) or pub_dt) <= obs_dt and b.get("price")
                ]
                if b_match:
                    b_end = float(b_match[-1]["price"])
                    bench_ret = round(((b_end - bench_base) / bench_base) * 100.0, 2)
                    rel_ret = round(raw_ret_pct - bench_ret, 2)

            results.append(
                {
                    "eval_id": f"{sig['id']}:{label}",
                    "signal_id": sig["id"],
                    "horizon_label": label,
                    "evaluated_at": to_iso(ref),
                    "reference_price": ref_price,
                    "observed_price": obs_price,
                    "asset_return_pct": raw_ret_pct,
                    "benchmark_ticker": bench_ticker,
                    "benchmark_return_pct": bench_ret,
                    "relative_return_pct": rel_ret,
                    "mfe_pct": mfe,
                    "mae_pct": mae,
                    "direction_correct": dir_correct,
                    "status": "scored",
                    "details": {
                        "observed_at": obs_snap["data_as_of"],
                        "published_at": sig["published_at"],
                        "no_future_data_verified": True,
                        "hypothetical_only": True,
                    },
                }
            )
        return results

    @staticmethod
    def _propose_weight_review(agg: dict[str, Any]) -> dict[str, Any] | None:
        """Propose scoring-weight review for owner approval (never auto-applied per §12)."""
        scored = int(agg.get("scored_signals", 0))
        if scored < 10:
            return None
        acc = (agg["direction_hits"] / scored) * 100.0
        if acc < 45.0:
            return {
                "status": "proposed_for_owner_approval",
                "auto_applied": False,
                "reason": f"Observed directional accuracy ({acc:.1f}% over {scored} scored horizons) is below 45%.",
                "suggestion": "Consider raising catalyst_significance (+5%) and evidence_quality (+5%) weights in Settings.",
            }
        return None
