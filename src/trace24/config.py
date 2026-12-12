"""Configuration management, liquidity presets, and safe defaults (Directive v1.1 §17)."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from trace24.security import assert_no_trading_credentials

LIQUIDITY_PRESETS: dict[str, dict[str, Any]] = {
    "aggressive": {
        "label": "Aggressive",
        "description": "Early-stage & higher-beta discovery (lower volume and token-age floor).",
        "equity_min_avg_daily_value_usd": 2_000_000,
        "crypto_min_24h_volume_usd": 1_000_000,
        "crypto_min_token_age_days": 30,
        "max_risk_score_for_brief": 70,
    },
    "moderate": {
        "label": "Moderate",
        "description": "Directive v1.1 baseline balanced liquidity floor.",
        "equity_min_avg_daily_value_usd": 10_000_000,
        "crypto_min_24h_volume_usd": 5_000_000,
        "crypto_min_token_age_days": 90,
        "max_risk_score_for_brief": 70,
    },
    "conservative": {
        "label": "Conservative",
        "description": "Large-cap equities and deeply liquid, established crypto assets.",
        "equity_min_avg_daily_value_usd": 50_000_000,
        "crypto_min_24h_volume_usd": 50_000_000,
        "crypto_min_token_age_days": 180,
        "max_risk_score_for_brief": 65,
    },
    "no_loss_level_gain": {
        "label": "No-Loss / Level Gain",
        "description": (
            "Strictest capital-preservation liquidity & depth floor (mega-cap equities/ETFs "
            "and top-tier crypto majors only; note: research filter only, never a guarantee against loss)."
        ),
        "equity_min_avg_daily_value_usd": 250_000_000,
        "crypto_min_24h_volume_usd": 250_000_000,
        "crypto_min_token_age_days": 365,
        "max_risk_score_for_brief": 50,
    },
}

DEFAULT_EQUITY_UNIVERSE: list[dict[str, str]] = [
    {"ticker": "SPY", "name": "SPDR S&P 500 ETF Trust", "venue": "NYSE Arca", "stooq": "spy.us"},
    {"ticker": "QQQ", "name": "Invesco QQQ Trust", "venue": "NASDAQ", "stooq": "qqq.us"},
    {"ticker": "AAPL", "name": "Apple Inc.", "venue": "NASDAQ", "stooq": "aapl.us"},
    {"ticker": "MSFT", "name": "Microsoft Corporation", "venue": "NASDAQ", "stooq": "msft.us"},
    {"ticker": "NVDA", "name": "NVIDIA Corporation", "venue": "NASDAQ", "stooq": "nvda.us"},
    {"ticker": "AMZN", "name": "Amazon.com Inc.", "venue": "NASDAQ", "stooq": "amzn.us"},
    {"ticker": "GOOGL", "name": "Alphabet Inc.", "venue": "NASDAQ", "stooq": "googl.us"},
    {"ticker": "META", "name": "Meta Platforms Inc.", "venue": "NASDAQ", "stooq": "meta.us"},
    {"ticker": "TSLA", "name": "Tesla Inc.", "venue": "NASDAQ", "stooq": "tsla.us"},
    {"ticker": "AMD", "name": "Advanced Micro Devices Inc.", "venue": "NASDAQ", "stooq": "amd.us"},
    {"ticker": "JPM", "name": "JPMorgan Chase & Co.", "venue": "NYSE", "stooq": "jpm.us"},
    {"ticker": "XOM", "name": "Exxon Mobil Corporation", "venue": "NYSE", "stooq": "xom.us"},
    {"ticker": "COIN", "name": "Coinbase Global Inc.", "venue": "NASDAQ", "stooq": "coin.us"},
    {"ticker": "MSTR", "name": "Strategy Inc.", "venue": "NASDAQ", "stooq": "mstr.us"},
    {"ticker": "PLTR", "name": "Palantir Technologies Inc.", "venue": "NASDAQ", "stooq": "pltr.us"},
]

DEFAULT_CONFIG: dict[str, Any] = {
    "version": "1.1",
    "run_mode": "local",  # local | standalone | ai_host
    "timezone": "Asia/Manila",
    "brief_time": "07:00",
    "data_dir": "./data",
    "server": {
        "host": "127.0.0.1",
        "port": 8724,
    },
    "markets": {
        "equities_enabled": True,
        "crypto_enabled": True,
        "crypto_top_n": 50,
        "equity_universe": DEFAULT_EQUITY_UNIVERSE,
    },
    "watchlist": [],  # empty = screen full universe
    "target_accounts": [],  # e.g. [{"platform": "bluesky", "handle": "bloomberg.com", "label": "Bloomberg"}]
    "screening": {
        "candidate_cap": 30,
        "max_targets_published": 10,
        "min_targets_for_brief": 3,
        "risk_alert_threshold": 70,
        "liquidity_preset": "moderate",  # aggressive | moderate | conservative | no_loss_level_gain
        "custom_liquidity": None,  # optional override dict
    },
    "scoring_weights": {
        "technical_strength": 0.25,
        "catalyst_significance": 0.25,
        "volume_and_liquidity": 0.15,
        "target_account_activity": 0.15,
        "persistence_7d": 0.10,
        "evidence_quality": 0.10,
    },
    "ai": {
        "provider": "auto",  # auto | gemini | openai_compatible | anthropic | ollama | ai_host | deterministic
        "model": "gemini-2.5-flash",
        "base_url": "",
        "daily_cost_cap_usd": 5.00,
        "max_single_run_pct_of_daily": 0.30,  # Hard 30% single-run context/budget ceiling
        "context_window_tokens": 128000,
        "estimated_input_cost_per_1m_usd": 0.15,
        "estimated_output_cost_per_1m_usd": 0.60,
        "require_confirmation_on_cap_risk": True,
    },
    "sources": {
        "sec_user_agent": "TRACE24-Research/1.1 (local-owner@trace24.local)",
        "equities": {
            "stooq_enabled": True,
            "finnhub_enabled": False,
            "polygon_enabled": False,
        },
        "crypto": {
            "coingecko_enabled": True,
            "coinbase_enabled": True,
            "hyperliquid_enabled": True,
        },
        "news": {
            "sec_edgar_enabled": True,
            "federal_reserve_enabled": True,
            "coindesk_rss_enabled": True,
            "cnbc_rss_enabled": True,
        },
        "target_accounts": {
            "bluesky_enabled": True,
            "github_releases_enabled": True,
        },
    },
    "feeds": {
        "public_url": "http://127.0.0.1:8724",
        "title": "TRACE24 Market Research Intelligence",
        "strip_non_redistributable_raw_values": True,
    },
    "retention": {
        "market_data_days": 7,  # Hard-capped at 7 in code
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override into a deep copy of base."""
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def get_active_liquidity_floor(cfg: dict[str, Any]) -> dict[str, Any]:
    """Resolve the active liquidity floor thresholds from preset + optional custom overrides."""
    screening = cfg.get("screening", {})
    preset_key = str(screening.get("liquidity_preset", "moderate")).strip().lower()
    # Normalize human-friendly aliases
    alias_map = {
        "agressive": "aggressive",
        "no-loss/level gain": "no_loss_level_gain",
        "no-loss": "no_loss_level_gain",
        "level gain": "no_loss_level_gain",
        "no_loss": "no_loss_level_gain",
    }
    preset_key = alias_map.get(preset_key, preset_key)
    if preset_key not in LIQUIDITY_PRESETS:
        preset_key = "moderate"
    floor = copy.deepcopy(LIQUIDITY_PRESETS[preset_key])
    floor["preset"] = preset_key
    custom = screening.get("custom_liquidity")
    if isinstance(custom, dict):
        for field in (
            "equity_min_avg_daily_value_usd",
            "crypto_min_24h_volume_usd",
            "crypto_min_token_age_days",
            "max_risk_score_for_brief",
        ):
            if field in custom and custom[field] is not None:
                floor[field] = custom[field]
    return floor


def validate_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate and enforce hard guardrails on configuration."""
    assert_no_trading_credentials(cfg)
    assert_no_trading_credentials(dict(os.environ))

    # Enforce hard 7-day retention ceiling
    ret_days = int(cfg.get("retention", {}).get("market_data_days", 7))
    if ret_days < 1 or ret_days > 7:
        raise ValueError("retention.market_data_days must be between 1 and 7 (strict 7-day cap).")

    # Enforce scoring weights sum to 1.0 (within rounding tolerance)
    weights = cfg.get("scoring_weights", {})
    total_w = sum(float(v) for v in weights.values())
    if not (0.99 <= total_w <= 1.01):
        raise ValueError(f"scoring_weights must sum to 1.0, got {total_w:.4f}.")

    # Enforce daily AI cost cap >= 0 and max single run <= 0.30
    ai = cfg.get("ai", {})
    cap = float(ai.get("daily_cost_cap_usd", 5.0))
    if cap < 0:
        raise ValueError("ai.daily_cost_cap_usd cannot be negative.")
    run_pct = float(ai.get("max_single_run_pct_of_daily", 0.30))
    if run_pct <= 0 or run_pct > 0.30:
        raise ValueError("ai.max_single_run_pct_of_daily must be > 0 and <= 0.30 (30% hard cap).")

    # Normalize liquidity preset key
    floor = get_active_liquidity_floor(cfg)
    cfg["screening"]["liquidity_preset"] = floor["preset"]
    return cfg


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load configuration from JSON file merged onto defaults, with env overrides."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if config_path is not None:
        path = Path(config_path)
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Config file must contain a JSON object.")
            cfg = deep_merge(cfg, raw)

    # Environment variable overrides (non-trading only)
    if os.getenv("TRACE24_DATA_DIR"):
        cfg["data_dir"] = os.environ["TRACE24_DATA_DIR"]
    if os.getenv("TRACE24_TIMEZONE"):
        cfg["timezone"] = os.environ["TRACE24_TIMEZONE"]
    if os.getenv("TRACE24_DAILY_AI_CAP_USD"):
        cfg["ai"]["daily_cost_cap_usd"] = float(os.environ["TRACE24_DAILY_AI_CAP_USD"])
    if os.getenv("TRACE24_AI_PROVIDER"):
        cfg["ai"]["provider"] = os.environ["TRACE24_AI_PROVIDER"]
    if os.getenv("TRACE24_AI_MODEL"):
        cfg["ai"]["model"] = os.environ["TRACE24_AI_MODEL"]
    if os.getenv("TRACE24_LIQUIDITY_PRESET"):
        cfg["screening"]["liquidity_preset"] = os.environ["TRACE24_LIQUIDITY_PRESET"]
    if os.getenv("TRACE24_SEC_USER_AGENT"):
        cfg["sources"]["sec_user_agent"] = os.environ["TRACE24_SEC_USER_AGENT"]
    if os.getenv("TRACE24_RUN_MODE"):
        cfg["run_mode"] = os.environ["TRACE24_RUN_MODE"]

    return validate_config(cfg)


def save_config(cfg: dict[str, Any], config_path: str | Path) -> Path:
    """Validate and atomically write configuration to JSON."""
    validated = validate_config(copy.deepcopy(cfg))
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(validated, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path
