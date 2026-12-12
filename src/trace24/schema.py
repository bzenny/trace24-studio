"""Canonical Signal Record Schema (§10) and machine validation."""

from __future__ import annotations

import re
from typing import Any

from trace24.security import MANDATORY_NOTICE
from trace24.time_utils import parse_iso

SIGNAL_ID_RE = re.compile(r"^t24-\d{8}-[A-Z0-9._-]{1,20}$")

VALID_ASSET_CLASSES = {"equity", "crypto"}
VALID_SESSION_STATUSES = {"open", "closed", "pre", "post", "continuous"}
VALID_CLASSIFICATIONS = {
    "Emerging",
    "Momentum continuation",
    "Potential breakout",
    "Potential reversal",
    "Catalyst-driven",
    "Elevated risk",
    "Watch only",
    "Invalidated",
}
VALID_DIRECTIONS = {"bullish", "bearish", "neutral-volatile"}
VALID_CONFIDENCES = {"high", "medium", "low"}
VALID_EVALUATIONS = {"pending", "scored", "expired"}

# Forbidden recommendation wording in summary/catalyst (§1)
FORBIDDEN_ADVICE_RE = re.compile(
    r"\b(strong\s+buy|strong\s+sell|buy\s+now|sell\s+now|guaranteed\s+(return|profit|gain)|"
    r"financial\s+advice:\s*buy|recommended\s+trade)\b",
    re.IGNORECASE,
)


class SchemaValidationError(ValueError):
    """Raised when a signal record fails strict §10 schema validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("Schema validation failed: " + "; ".join(errors))


def validate_signal_record(record: dict[str, Any], require_sources: bool = True) -> list[str]:
    """Validate a signal record strictly against Directive v1.1 §10.

    Returns a list of validation error strings (empty list == valid).
    """
    errors: list[str] = []
    if not isinstance(record, dict):
        return ["Record must be a JSON object."]

    required_keys = [
        "id",
        "asset",
        "published_at",
        "window",
        "data_as_of",
        "reference_price",
        "session_status",
        "classification",
        "direction",
        "opportunity_score",
        "risk_score",
        "confidence",
        "catalyst",
        "supporting",
        "contradicting",
        "summary",
        "invalidation",
        "upcoming_events",
        "sources",
        "expires_at",
        "revisions",
        "evaluation",
        "notice",
    ]
    for key in required_keys:
        if key not in record:
            errors.append(f"Missing required field '{key}'.")

    # id
    sig_id = record.get("id")
    if not isinstance(sig_id, str) or not SIGNAL_ID_RE.match(sig_id):
        errors.append(f"Invalid id format '{sig_id}'; expected 't24-YYYYMMDD-TICKER'.")

    # asset
    asset = record.get("asset")
    if not isinstance(asset, dict):
        errors.append("'asset' must be an object.")
    else:
        for f in ("name", "ticker", "class", "venue"):
            if f not in asset:
                errors.append(f"Missing asset.{f}.")
        if asset.get("class") not in VALID_ASSET_CLASSES:
            errors.append(f"asset.class must be one of {sorted(VALID_ASSET_CLASSES)}.")
        if not isinstance(asset.get("ticker"), str) or not asset.get("ticker", "").strip():
            errors.append("asset.ticker must be a non-empty string.")
        if not isinstance(asset.get("name"), str) or not asset.get("name", "").strip():
            errors.append("asset.name must be a non-empty string.")

    # timestamps & 7-day retention check
    pub_dt = _check_iso(record.get("published_at"), "published_at", errors)
    data_dt = _check_iso(record.get("data_as_of"), "data_as_of", errors)
    exp_dt = _check_iso(record.get("expires_at"), "expires_at", errors)
    if pub_dt and exp_dt:
        delta_days = (exp_dt - pub_dt).total_seconds() / 86400.0
        if delta_days <= 0 or delta_days > 7.01:
            errors.append(f"expires_at must be within (0, 7] days of published_at (got {delta_days:.2f}d).")

    # window
    window = record.get("window")
    if not isinstance(window, dict):
        errors.append("'window' must be an object with start and end.")
    else:
        w_start = _check_iso(window.get("start"), "window.start", errors)
        w_end = _check_iso(window.get("end"), "window.end", errors)
        if w_start and w_end:
            span_h = (w_end - w_start).total_seconds() / 3600.0
            if span_h <= 0 or span_h > 24.05:
                errors.append(f"window span must enforce 24h primary window (got {span_h:.2f}h).")

    # reference_price (allows null ONLY with explicit missing reason or redaction reason)
    ref_price = record.get("reference_price")
    if not isinstance(ref_price, dict):
        errors.append("'reference_price' must be an object.")
    else:
        val = ref_price.get("value")
        if val is None:
            if not (ref_price.get("missing_reason") or ref_price.get("redacted_reason")):
                errors.append("reference_price.value is null without a missing_reason/redacted_reason.")
        elif not isinstance(val, (int, float)) or isinstance(val, bool) or val <= 0:
            errors.append("reference_price.value must be a positive number or null with reason.")
        if not isinstance(ref_price.get("currency"), str) or not ref_price.get("currency"):
            errors.append("reference_price.currency must be a non-empty string.")

    # enums
    if record.get("session_status") not in VALID_SESSION_STATUSES:
        errors.append(f"Invalid session_status '{record.get('session_status')}'.")
    if record.get("classification") not in VALID_CLASSIFICATIONS:
        errors.append(f"Invalid classification '{record.get('classification')}'.")
    if record.get("direction") not in VALID_DIRECTIONS:
        errors.append(f"Invalid direction '{record.get('direction')}'.")
    if record.get("confidence") not in VALID_CONFIDENCES:
        errors.append(f"Invalid confidence '{record.get('confidence')}'.")
    if record.get("evaluation") not in VALID_EVALUATIONS:
        errors.append(f"Invalid evaluation '{record.get('evaluation')}'.")

    # scores (0-100, separate opportunity and risk)
    for score_field in ("opportunity_score", "risk_score"):
        sc = record.get(score_field)
        if not isinstance(sc, (int, float)) or isinstance(sc, bool) or not (0 <= sc <= 100):
            errors.append(f"{score_field} must be a number in [0, 100].")

    # catalyst
    catalyst = record.get("catalyst")
    if not isinstance(catalyst, dict):
        errors.append("'catalyst' must be an object.")
    else:
        if not isinstance(catalyst.get("summary"), str) or not catalyst.get("summary", "").strip():
            errors.append("catalyst.summary must be a non-empty string.")
        if not isinstance(catalyst.get("verified"), bool):
            errors.append("catalyst.verified must be a boolean.")

    # lists
    for list_field in ("supporting", "contradicting", "invalidation", "upcoming_events", "revisions"):
        if not isinstance(record.get(list_field), list):
            errors.append(f"'{list_field}' must be a list.")

    # summary + no buy/sell advice check
    summary = record.get("summary")
    if not isinstance(summary, str) or len(summary.strip()) < 15:
        errors.append("summary must be a concise 2-3 sentence string (>=15 chars).")
    elif FORBIDDEN_ADVICE_RE.search(summary):
        errors.append("summary contains prohibited buy/sell recommendation wording (§1).")

    # sources
    sources = record.get("sources")
    if not isinstance(sources, list):
        errors.append("'sources' must be a list.")
    else:
        if require_sources and len(sources) == 0:
            errors.append("Published signal must contain at least one traceable source reference.")
        for idx, src in enumerate(sources):
            if not isinstance(src, dict):
                errors.append(f"sources[{idx}] must be an object.")
                continue
            for sf in ("title", "url", "retrieved_at"):
                if not isinstance(src.get(sf), str) or not src.get(sf, "").strip():
                    errors.append(f"sources[{idx}].{sf} must be a non-empty string.")
            _check_iso(src.get("retrieved_at"), f"sources[{idx}].retrieved_at", errors)

    # mandatory disclaimer notice (§1)
    if record.get("notice") != MANDATORY_NOTICE:
        errors.append("Missing or altered mandatory §1 disclaimer notice.")

    # Check data_as_of isn't mysteriously in the future relative to published_at (>5 min skew)
    if pub_dt and data_dt and (data_dt - pub_dt).total_seconds() > 300:
        errors.append("data_as_of cannot be in the future relative to published_at.")

    return errors


def assert_valid_signal_record(record: dict[str, Any], require_sources: bool = True) -> None:
    """Raise SchemaValidationError if the signal record is invalid."""
    errs = validate_signal_record(record, require_sources=require_sources)
    if errs:
        raise SchemaValidationError(errs)


def _check_iso(value: Any, field_name: str, errors: list[str]):
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{field_name} must be a non-empty ISO-8601 string.")
        return None
    try:
        return parse_iso(value)
    except Exception:
        errors.append(f"{field_name} is not a valid ISO-8601 timestamp: {value!r}.")
        return None


CANONICAL_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://trace24.local/schemas/signal-record-v1.1.json",
    "title": "TRACE24 Signal Record (Directive v1.1 §10)",
    "type": "object",
    "required": [
        "id", "asset", "published_at", "window", "data_as_of", "reference_price",
        "session_status", "classification", "direction", "opportunity_score",
        "risk_score", "confidence", "catalyst", "supporting", "contradicting",
        "summary", "invalidation", "upcoming_events", "sources", "expires_at",
        "revisions", "evaluation", "notice",
    ],
    "properties": {
        "id": {"type": "string", "pattern": "^t24-\\d{8}-[A-Z0-9._-]{1,20}$"},
        "asset": {
            "type": "object",
            "required": ["name", "ticker", "class", "venue"],
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "ticker": {"type": "string", "minLength": 1},
                "class": {"type": "string", "enum": ["equity", "crypto"]},
                "venue": {"type": "string"},
            },
        },
        "published_at": {"type": "string", "format": "date-time"},
        "window": {
            "type": "object",
            "required": ["start", "end"],
            "properties": {
                "start": {"type": "string", "format": "date-time"},
                "end": {"type": "string", "format": "date-time"},
            },
        },
        "data_as_of": {"type": "string", "format": "date-time"},
        "reference_price": {
            "type": "object",
            "required": ["value", "currency"],
            "properties": {
                "value": {"type": ["number", "null"]},
                "currency": {"type": "string"},
                "missing_reason": {"type": "string"},
                "redacted_reason": {"type": "string"},
            },
        },
        "session_status": {"type": "string", "enum": ["open", "closed", "pre", "post", "continuous"]},
        "classification": {"type": "string", "enum": sorted(VALID_CLASSIFICATIONS)},
        "direction": {"type": "string", "enum": sorted(VALID_DIRECTIONS)},
        "opportunity_score": {"type": "number", "minimum": 0, "maximum": 100},
        "risk_score": {"type": "number", "minimum": 0, "maximum": 100},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "catalyst": {
            "type": "object",
            "required": ["summary", "verified"],
            "properties": {
                "summary": {"type": "string", "minLength": 1},
                "verified": {"type": "boolean"},
            },
        },
        "supporting": {"type": "array", "items": {"type": "string"}},
        "contradicting": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string", "minLength": 15},
        "invalidation": {"type": "array", "items": {"type": "string"}},
        "upcoming_events": {"type": "array", "items": {"type": "string"}},
        "sources": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["title", "url", "retrieved_at"],
                "properties": {
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "retrieved_at": {"type": "string", "format": "date-time"},
                    "source_id": {"type": "string"},
                    "tier": {"type": "string", "enum": ["primary", "secondary", "social"]},
                },
            },
        },
        "expires_at": {"type": "string", "format": "date-time"},
        "revisions": {"type": "array", "items": {"type": "object"}},
        "evaluation": {"type": "string", "enum": ["pending", "scored", "expired"]},
        "notice": {"type": "string", "const": MANDATORY_NOTICE},
    },
}
