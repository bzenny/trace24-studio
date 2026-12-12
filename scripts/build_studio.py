#!/usr/bin/env python3
"""Build TRACE24 static GitHub Pages Analyst Studio (`docs/`).

Runs inside GitHub Actions (07:00 Asia/Manila cron or manual workflow_dispatch) or locally.
Enforces strict 7-day expiry, $5/day & 30% single-run budget cap, and §5 public-feed licence redaction.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trace24.adapters.registry import get_redistribution_map, get_source_register  # noqa: E402
from trace24.budget import AIBudgetController  # noqa: E402
from trace24.config import get_active_liquidity_floor, load_config  # noqa: E402
from trace24.evaluation import SignalEvaluator  # noqa: E402
from trace24.feeds import (  # noqa: E402
    build_in_app_ticker,
    generate_json_feed_1_1,
    generate_rss_2_0,
    serialize_json_feed,
)
from trace24.pipeline import Trace24Pipeline  # noqa: E402
from trace24.security import MANDATORY_NOTICE, strip_non_redistributable_for_feed  # noqa: E402
from trace24.storage import Trace24Storage  # noqa: E402
from trace24.time_utils import build_temporal_windows, utc_now  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Build TRACE24 static GitHub Pages Analyst Studio")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--docs-dir", default=str(ROOT / "docs"))
    ap.add_argument("--data-dir", default=None, help="Override SQLite data dir")
    ap.add_argument("--export-only", action="store_true", help="Skip live fetch; export existing DB state")
    ap.add_argument("--confirm-over-cap", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.data_dir:
        cfg["data_dir"] = args.data_dir
    if os.getenv("TRACE24_PUBLIC_URL"):
        cfg["feeds"]["public_url"] = os.environ["TRACE24_PUBLIC_URL"]

    storage = Trace24Storage(cfg["data_dir"])
    storage.purge_expired()

    run_status = "export_only"
    if not args.export_only:
        pipeline = Trace24Pipeline(cfg, storage)
        res = pipeline.run_full_cycle(confirm_over_cap=args.confirm_over_cap)
        run_status = res.get("status", "completed")
        if run_status == "awaiting_budget_confirmation":
            print("BUDGET GATE PAUSED (Inform Before Moving):", res.get("message"), file=sys.stderr)
            return 2
        SignalEvaluator(storage).evaluate_all_signals()
        storage.purge_expired()

    # Prepare static JSON payloads for GitHub Pages (`docs/`)
    docs = Path(args.docs_dir)
    (docs / "data").mkdir(parents=True, exist_ok=True)
    (docs / "feeds").mkdir(parents=True, exist_ok=True)

    public_strip = bool(cfg.get("feeds", {}).get("strip_non_redistributable_raw_values", True))
    red_map = get_redistribution_map()

    def _safe_list(recs: list[dict]) -> list[dict]:
        return [strip_non_redistributable_for_feed(r, red_map) for r in recs] if public_strip else recs

    brief = storage.get_latest_daily_brief()
    targets = _safe_list(storage.list_signals(feed_bucket="daily_brief", limit=20))
    alerts = _safe_list(storage.list_signals(feed_bucket="risk_alerts", limit=20))
    all_signals = _safe_list(storage.list_signals(limit=100))

    if brief:
        brief["targets"] = targets
        brief["risk_alerts"] = alerts

    budget = AIBudgetController(cfg, storage)
    est = budget.estimate_pipeline_run(candidate_count=int(cfg["screening"]["candidate_cap"]), is_zero_cost_provider=False)
    meter = budget.preflight_check(est["estimated_cost_usd"], est["estimated_total_tokens"])

    overview = {
        "mode": "github_pages_static",
        "run_status": run_status,
        "notice": MANDATORY_NOTICE,
        "brief": brief,
        "targets": targets,
        "risk_alerts": alerts,
        "ticker": build_in_app_ticker(targets, alerts),
        "liquidity_floor": get_active_liquidity_floor(cfg),
        "budget_meter": meter.to_dict(),
        "aggregate_eval": storage.get_aggregate_evaluation_stats(),
        "public_redaction_active": public_strip,
    }
    trace = {
        "windows": build_temporal_windows(utc_now()).to_dict(),
        "retention_days": 7,
        "signals": all_signals,
        "evaluations": storage.list_signal_evaluations(limit=200),
        "aggregate": storage.get_aggregate_evaluation_stats(),
        "notice": MANDATORY_NOTICE,
    }
    health_rows = storage.list_source_health(limit=80)
    latest_health = {}
    for row in health_rows:
        latest_health.setdefault(row["source_id"], row)
    sources = {
        "sources": get_source_register(),
        "latest_health": latest_health,
        "config_summary": {
            "timezone": cfg["timezone"],
            "brief_time": cfg["brief_time"],
            "liquidity_preset": get_active_liquidity_floor(cfg),
            "daily_ai_cost_cap_usd": cfg["ai"]["daily_cost_cap_usd"],
            "single_run_cap_pct": int(round(cfg["ai"]["max_single_run_pct_of_daily"] * 100)),
            "watchlist": cfg.get("watchlist", []),
            "target_accounts": cfg.get("target_accounts", []),
        },
    }

    (docs / "data" / "overview.json").write_text(json.dumps(overview, indent=2), encoding="utf-8")
    (docs / "data" / "trace.json").write_text(json.dumps(trace, indent=2), encoding="utf-8")
    (docs / "data" / "sources.json").write_text(json.dumps(sources, indent=2), encoding="utf-8")

    # Valid RSS 2.0 & JSON Feed 1.1
    (docs / "feeds" / "rss.xml").write_text(
        generate_rss_2_0(cfg, targets, alerts, brief=brief), encoding="utf-8"
    )
    (docs / "feeds" / "feed.json").write_text(
        serialize_json_feed(generate_json_feed_1_1(cfg, targets, alerts, brief=brief)),
        encoding="utf-8",
    )

    print(f"Built TRACE24 GitHub Analyst Studio in {docs.resolve()} (status={run_status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
