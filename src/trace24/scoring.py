"""Transparent Scoring Engine, Publication Gate, Classification, and Ranking (§8 & §9)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from trace24.config import get_active_liquidity_floor
from trace24.security import MANDATORY_NOTICE
from trace24.time_utils import (
    DEFAULT_TIMEZONE,
    RETENTION_DAYS,
    build_temporal_windows,
    compute_expiration,
    local_date_str,
    to_iso,
    utc_now,
)


def compute_component_scores(
    candidate: dict[str, Any],
    tech_out: dict[str, Any],
    catalyst_out: dict[str, Any],
    risk_out: dict[str, Any],
    liquidity_floor: dict[str, Any],
) -> dict[str, float]:
    """Compute the 6 transparent opportunity components (each 0-100)."""
    snap = candidate["snapshot"]
    ind = snap.get("indicators") or {}
    events_24h = candidate.get("events_24h", [])
    events_7d = candidate.get("events_7d", [])

    # 1. Technical strength (25%)
    tech_score = float(tech_out["technical_score"])

    # 2. Catalyst significance (25%)
    cat_score = float(catalyst_out["catalyst_score"])

    # 3. Volume and liquidity (15%)
    if snap["asset_class"] == "equity":
        liq_val = float(snap.get("avg_daily_value_usd") or snap.get("volume_24h_usd") or 0.0)
        floor_val = max(1.0, float(liquidity_floor["equity_min_avg_daily_value_usd"]))
    else:
        liq_val = float(snap.get("volume_24h_usd") or 0.0)
        floor_val = max(1.0, float(liquidity_floor["crypto_min_24h_volume_usd"]))
    liq_ratio = liq_val / floor_val
    rel_vol = float(ind.get("relative_volume") or 1.0)
    vol_liq_score = min(100.0, round(min(60.0, liq_ratio * 25.0) + min(40.0, rel_vol * 20.0), 1))

    # 4. Target-account activity (15%)
    acct_events = [e for e in events_24h if e.get("event_type") in {"target_account_post", "protocol_release"}]
    acct_score = min(100.0, round(len(acct_events) * 45.0, 1)) if acct_events else 20.0

    # 5. Persistence over 7-day window (10%)
    prior_days_hits = max(0, len(events_7d) - len(events_24h))
    prior_snaps = int(candidate.get("prior_7d_snapshots", 0))
    persistence_score = min(100.0, round(25.0 + prior_days_hits * 18.0 + min(30.0, prior_snaps * 6.0), 1))

    # 6. Evidence quality (10%)
    if catalyst_out.get("has_primary_source") and not risk_out["freshness"]["is_stale"]:
        evidence_score = 92.0
    elif catalyst_out.get("verified") and not risk_out["freshness"]["is_stale"]:
        evidence_score = 78.0
    elif len(events_24h) > 0 and not risk_out["freshness"]["is_stale"]:
        evidence_score = 52.0
    else:
        evidence_score = 25.0

    return {
        "technical_strength": tech_score,
        "catalyst_significance": cat_score,
        "volume_and_liquidity": vol_liq_score,
        "target_account_activity": acct_score,
        "persistence_7d": persistence_score,
        "evidence_quality": evidence_score,
    }


def compute_opportunity_score(components: dict[str, float], weights: dict[str, float]) -> float:
    """Weighted sum of the 6 components (never folds risk into opportunity)."""
    total = 0.0
    for k, w in weights.items():
        total += float(components.get(k, 0.0)) * float(w)
    return max(0.0, min(100.0, round(total, 1)))


def determine_confidence(
    catalyst_out: dict[str, Any],
    risk_out: dict[str, Any],
    source_count: int,
) -> str:
    """Evidence confidence: high | medium | low."""
    if risk_out["freshness"]["is_stale"] or not risk_out["liquidity_ok"]:
        return "low"
    if catalyst_out.get("has_primary_source") and source_count >= 2 and not risk_out.get("disagreement"):
        return "high"
    if catalyst_out.get("verified") and source_count >= 1:
        return "medium"
    return "low"


def determine_classification(
    tech_out: dict[str, Any],
    catalyst_out: dict[str, Any],
    risk_out: dict[str, Any],
    risk_threshold: float,
) -> str:
    """Assign exactly one §9 classification."""
    if risk_out["risk_score"] >= risk_threshold or risk_out["blocked"]:
        return "Elevated risk"
    if tech_out.get("breakout_up") or tech_out.get("breakdown_down"):
        return "Potential breakout"
    if tech_out.get("reversal_flag"):
        return "Potential reversal"
    if catalyst_out.get("verified") and catalyst_out.get("catalyst_score", 0) >= 75:
        return "Catalyst-driven"
    if tech_out.get("trend") in {"uptrend", "downtrend"} and tech_out.get("technical_score", 0) >= 65:
        return "Momentum continuation"
    if tech_out.get("technical_score", 0) >= 55 and catalyst_out.get("verified"):
        return "Emerging"
    return "Watch only"


def evaluate_publication_gate(
    catalyst_out: dict[str, Any],
    risk_out: dict[str, Any],
    confidence: str,
) -> tuple[bool, list[str]]:
    """Enforce all 5 mandatory §8 Publication Gate rules."""
    reasons: list[str] = []
    if not (catalyst_out.get("verified") or catalyst_out.get("has_primary_source")):
        reasons.append("Gate failed: lacks a verified catalyst or primary-source event.")
    if confidence not in {"medium", "high"}:
        reasons.append(f"Gate failed: evidence confidence is '{confidence}' (requires medium or high).")
    if risk_out["freshness"]["is_stale"]:
        reasons.append(f"Gate failed: stale data ({risk_out['freshness']['note']}).")
    if not risk_out["liquidity_ok"]:
        reasons.append("Gate failed: asset liquidity is below configured floor.")
    if risk_out["blocked"]:
        reasons.append("Gate failed: blocked by Risk Analyst (" + "; ".join(risk_out["block_reasons"]) + ").")
    return (len(reasons) == 0), reasons


def build_signal_record(
    candidate: dict[str, Any],
    tech_out: dict[str, Any],
    catalyst_out: dict[str, Any],
    risk_out: dict[str, Any],
    cfg: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Assemble a schema-valid §10 Signal Record with gate metadata."""
    ref = now or utc_now()
    tz_name = str(cfg.get("timezone", DEFAULT_TIMEZONE))
    windows = build_temporal_windows(ref)
    snap = candidate["snapshot"]
    events_24h: list[dict[str, Any]] = candidate.get("events_24h", [])

    liquidity_floor = get_active_liquidity_floor(cfg)
    weights = cfg.get("scoring_weights", {})
    risk_threshold = min(
        float(cfg.get("screening", {}).get("risk_alert_threshold", 70)),
        float(liquidity_floor.get("max_risk_score_for_brief", 70)),
    )

    components = compute_component_scores(candidate, tech_out, catalyst_out, risk_out, liquidity_floor)
    opp_score = compute_opportunity_score(components, weights)
    risk_score = float(risk_out["risk_score"])

    # Deduplicated traceable sources (§14: every published record must have traceable sources)
    sources: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    if snap.get("source_url"):
        sources.append(
            {
                "title": snap.get("source_title") or f"Market data ({snap['source_id']})",
                "url": snap["source_url"],
                "retrieved_at": snap.get("retrieved_at") or (to_iso(ref) or ""),
                "source_id": snap["source_id"],
                "tier": snap.get("reliability_tier", "secondary"),
            }
        )
        seen_urls.add(snap["source_url"])

    for ev in events_24h[:6]:
        u = ev.get("url") or ""
        if u and u not in seen_urls:
            sources.append(
                {
                    "title": ev.get("title", "Event source")[:160],
                    "url": u,
                    "retrieved_at": ev.get("retrieved_at") or (to_iso(ref) or ""),
                    "source_id": ev.get("source_id", "unknown"),
                    "tier": ev.get("reliability_tier", "secondary"),
                }
            )
            seen_urls.add(u)

    confidence = determine_confidence(catalyst_out, risk_out, len(sources))
    gate_passed, gate_failures = evaluate_publication_gate(catalyst_out, risk_out, confidence)
    classification = determine_classification(tech_out, catalyst_out, risk_out, risk_threshold)

    # Direction: never buy/sell; preserve neutral-volatile when analysts disagree
    if risk_out.get("disagreement"):
        direction = "neutral-volatile"
    elif tech_out["direction"] in {"bullish", "bearish"}:
        direction = tech_out["direction"]
    else:
        direction = catalyst_out["direction"]

    supporting = list(dict.fromkeys(tech_out["supporting"] + catalyst_out["supporting"]))[:6]
    contradicting = list(
        dict.fromkeys(tech_out["contradicting"] + catalyst_out["contradicting"] + risk_out["contradicting"])
    )[:6]

    # Build factual 2-3 sentence summary without advice wording
    move_str = (
        f"{snap['change_24h_pct']:+.2f}% over the 24h window"
        if snap.get("change_24h_pct") is not None
        else "observed in the 24h window"
    )
    stale_prefix = "[STALE DATA] " if risk_out["freshness"]["is_stale"] else ""
    summary = (
        f"{stale_prefix}{snap['asset_name']} ({snap['ticker']}) moved {move_str} "
        f"with a {classification.lower()} setup ({direction} bias; opp {opp_score:.0f}/100, risk {risk_score:.0f}/100). "
        f"Primary driver: {catalyst_out['catalyst_summary'].rstrip('.')}. "
        f"Risk assessment flags {len(contradicting)} counter-indicator(s); "
        f"key invalidation: {risk_out['invalidation'][0]}"
    )

    ref_price: dict[str, Any] = {
        "value": snap.get("price"),
        "currency": snap.get("currency", "USD"),
    }
    if snap.get("price") is None:
        ref_price["missing_reason"] = "Upstream source returned no price print for the window."

    ticker_clean = snap["ticker"].upper().replace(" ", "")
    sig_id = f"t24-{local_date_str(ref, tz_name)}-{ticker_clean}"

    record: dict[str, Any] = {
        "id": sig_id,
        "asset": {
            "name": snap["asset_name"],
            "ticker": ticker_clean,
            "class": snap["asset_class"],
            "venue": snap["venue"],
        },
        "published_at": to_iso(ref),
        "window": {
            "start": to_iso(windows.primary_start),
            "end": to_iso(windows.primary_end),
        },
        "data_as_of": snap["data_as_of"],
        "reference_price": ref_price,
        "session_status": snap.get("session_status", "continuous"),
        "classification": classification,
        "direction": direction,
        "opportunity_score": opp_score,
        "risk_score": risk_score,
        "confidence": confidence,
        "catalyst": {
            "summary": catalyst_out["catalyst_summary"],
            "verified": bool(catalyst_out["verified"]),
        },
        "supporting": supporting,
        "contradicting": contradicting,
        "summary": summary,
        "invalidation": risk_out["invalidation"],
        "upcoming_events": catalyst_out.get("upcoming_events", []),
        "sources": sources,
        "expires_at": to_iso(compute_expiration(ref, RETENTION_DAYS)),
        "revisions": [],
        "evaluation": "pending",
        "notice": MANDATORY_NOTICE,
        # Transparent diagnostic metadata (stripped if needed for strict public RSS)
        "freshness": risk_out["freshness"],
        "score_breakdown": components,
        "analyst_providers": {
            "technical": tech_out["provider"],
            "catalyst": catalyst_out["provider"],
            "risk": risk_out["provider"],
        },
        "_has_non_redistributable_market_data": not bool(snap.get("redistribution_allowed", False)),
    }

    # Route bucket per §8 & §11:
    # - Gate passed & risk < risk_threshold -> daily_brief
    # - High risk (>= risk_threshold) OR verified catalyst blocked by stale data -> risk_alerts
    # - Otherwise -> gated_out
    if gate_passed and risk_score < risk_threshold:
        bucket = "daily_brief"
    elif (risk_score >= risk_threshold or (risk_out["freshness"]["is_stale"] and catalyst_out.get("verified"))) and len(sources) > 0:
        bucket = "risk_alerts"
    else:
        bucket = "gated_out"

    return {
        "record": record,
        "gate_passed": gate_passed,
        "gate_failures": gate_failures,
        "feed_bucket": bucket,
    }


def rank_and_partition_signals(
    evaluated_items: list[dict[str, Any]],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """Rank gated signals by opportunity score, cap at 10, split Risk Alerts, handle <3 targets (§8)."""
    screening = cfg.get("screening", {})
    max_targets = int(screening.get("max_targets_published", 10))
    min_targets = int(screening.get("min_targets_for_brief", 3))

    brief_candidates = [x for x in evaluated_items if x["feed_bucket"] == "daily_brief"]
    risk_alerts = [x for x in evaluated_items if x["feed_bucket"] == "risk_alerts"]
    gated_out = [x for x in evaluated_items if x["feed_bucket"] == "gated_out"]

    brief_candidates.sort(key=lambda x: (-x["record"]["opportunity_score"], x["record"]["risk_score"]))
    risk_alerts.sort(key=lambda x: (-x["record"]["risk_score"], -x["record"]["opportunity_score"]))

    published_targets = brief_candidates[:max_targets]
    no_strong_signals = len(published_targets) < min_targets
    no_signal_reason = None
    if no_strong_signals:
        no_signal_reason = (
            f"No strong signals today: only {len(published_targets)} candidate(s) cleared all publication "
            f"gates (minimum required: {min_targets}; {len(risk_alerts)} routed to Risk Alerts, "
            f"{len(gated_out)} blocked by gate/risk/freshness/liquidity filters)."
        )

    return {
        "published_targets": [x["record"] for x in published_targets],
        "risk_alerts": [x["record"] for x in risk_alerts[:max_targets]],
        "gated_out": [
            {
                "id": x["record"]["id"],
                "ticker": x["record"]["asset"]["ticker"],
                "opportunity_score": x["record"]["opportunity_score"],
                "risk_score": x["record"]["risk_score"],
                "gate_failures": x["gate_failures"],
            }
            for x in gated_out
        ],
        "no_strong_signals": no_strong_signals,
        "no_signal_reason": no_signal_reason,
    }
