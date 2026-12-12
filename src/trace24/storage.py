"""Dual-database SQLite storage enforcing strict 7-day expiry on all market intelligence (§4).

Database 1 — `market_intel.db` (EPHEMERAL, STRICT 7-DAY ROLLING RETENTION):
  - raw_items, normalized_events, market_snapshots, signals, signal_evaluations,
    daily_briefs, source_health_runs, ephemeral_logs, http_cache
  - Every table carries `expires_at` capped at <= 7 days from collection.
  - `purge_expired()` physically deletes expired rows, purges expired cache/log files,
    checkpoints WAL, and runs VACUUM so deleted market data does not persist in free pages.

Database 2 — `persistent.db` (INDEFINITE, ZERO MARKET DATA):
  - owner_settings, watchlists, target_accounts, ai_usage_ledger (cost/token counts only),
    aggregate_evaluation_stats (counts and rates only, no market data per §4).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from trace24.schema import assert_valid_signal_record
from trace24.time_utils import RETENTION_DAYS, compute_expiration, parse_iso, to_iso, utc_now


class Trace24Storage:
    """Thread-safe dual SQLite storage manager with automatic 7-day expiration."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = self.data_dir / "ephemeral_cache"
        self.logs_dir = self.data_dir / "ephemeral_logs"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self.market_db_path = self.data_dir / "market_intel.db"
        self.persistent_db_path = self.data_dir / "persistent.db"
        self._lock = threading.RLock()

        self._init_market_db()
        self._init_persistent_db()

    def _connect(self, path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _init_market_db(self) -> None:
        with self._lock, self._connect(self.market_db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS raw_items (
                    id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    dedupe_hash TEXT NOT NULL,
                    ticker TEXT,
                    title TEXT,
                    url TEXT,
                    published_at TEXT,
                    retrieved_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_raw_items_exp ON raw_items(expires_at);
                CREATE INDEX IF NOT EXISTS idx_raw_items_dedupe ON raw_items(dedupe_hash);

                CREATE TABLE IF NOT EXISTS normalized_events (
                    event_id TEXT PRIMARY KEY,
                    dedupe_hash TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    ticker TEXT,
                    asset_class TEXT,
                    source_id TEXT NOT NULL,
                    reliability_tier TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT,
                    url TEXT NOT NULL,
                    event_time TEXT NOT NULL,
                    retrieved_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_exp ON normalized_events(expires_at);
                CREATE INDEX IF NOT EXISTS idx_events_ticker ON normalized_events(ticker);

                CREATE TABLE IF NOT EXISTS market_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    asset_name TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    venue TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    redistribution_allowed INTEGER NOT NULL DEFAULT 0,
                    price REAL,
                    currency TEXT NOT NULL,
                    change_24h_pct REAL,
                    volume_24h_usd REAL,
                    market_cap_usd REAL,
                    data_as_of TEXT NOT NULL,
                    retrieved_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    indicators_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snap_exp ON market_snapshots(expires_at);
                CREATE INDEX IF NOT EXISTS idx_snap_ticker_time ON market_snapshots(ticker, data_as_of);

                CREATE TABLE IF NOT EXISTS signals (
                    id TEXT PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    feed_bucket TEXT NOT NULL,  -- daily_brief | risk_alerts | gated_out
                    published_at TEXT NOT NULL,
                    data_as_of TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    opportunity_score REAL NOT NULL,
                    risk_score REAL NOT NULL,
                    classification TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    evaluation TEXT NOT NULL,
                    original_thesis_hash TEXT NOT NULL,
                    record_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_signals_exp ON signals(expires_at);
                CREATE INDEX IF NOT EXISTS idx_signals_bucket ON signals(feed_bucket, published_at);

                CREATE TABLE IF NOT EXISTS signal_evaluations (
                    eval_id TEXT PRIMARY KEY,
                    signal_id TEXT NOT NULL,
                    horizon_label TEXT NOT NULL,
                    evaluated_at TEXT NOT NULL,
                    reference_price REAL,
                    observed_price REAL,
                    asset_return_pct REAL,
                    benchmark_ticker TEXT,
                    benchmark_return_pct REAL,
                    relative_return_pct REAL,
                    mfe_pct REAL,
                    mae_pct REAL,
                    direction_correct INTEGER,
                    status TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_evals_exp ON signal_evaluations(expires_at);
                CREATE INDEX IF NOT EXISTS idx_evals_sig ON signal_evaluations(signal_id);

                CREATE TABLE IF NOT EXISTS daily_briefs (
                    brief_id TEXT PRIMARY KEY,
                    date_key TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    brief_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_briefs_exp ON daily_briefs(expires_at);

                CREATE TABLE IF NOT EXISTS source_health (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL,
                    item_count INTEGER NOT NULL DEFAULT 0,
                    latency_ms REAL,
                    error_message TEXT,
                    checked_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_health_exp ON source_health(expires_at);

                CREATE TABLE IF NOT EXISTS http_cache (
                    cache_key TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    cached_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    body_text TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cache_exp ON http_cache(expires_at);

                CREATE TABLE IF NOT EXISTS ephemeral_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL,
                    component TEXT NOT NULL,
                    message TEXT NOT NULL,
                    logged_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_logs_exp ON ephemeral_logs(expires_at);
                """
            )

    def _init_persistent_db(self) -> None:
        with self._lock, self._connect(self.persistent_db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ai_usage_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    analyst_role TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cost_usd REAL NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ai_usage_date ON ai_usage_ledger(date_key);

                CREATE TABLE IF NOT EXISTS aggregate_evaluation_stats (
                    stat_key TEXT PRIMARY KEY,
                    total_signals INTEGER NOT NULL DEFAULT 0,
                    scored_signals INTEGER NOT NULL DEFAULT 0,
                    expired_signals INTEGER NOT NULL DEFAULT 0,
                    invalidated_signals INTEGER NOT NULL DEFAULT 0,
                    direction_hits INTEGER NOT NULL DEFAULT 0,
                    avg_relative_return_pct REAL NOT NULL DEFAULT 0.0,
                    avg_mfe_pct REAL NOT NULL DEFAULT 0.0,
                    avg_mae_pct REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------
    # Ephemeral logging & cache (strictly <= 7 days)
    # ------------------------------------------------------------------
    def log_event(self, level: str, component: str, message: str, now: datetime | None = None) -> None:
        ref = now or utc_now()
        exp = compute_expiration(ref, RETENTION_DAYS)
        with self._lock, self._connect(self.market_db_path) as conn:
            conn.execute(
                "INSERT INTO ephemeral_logs(level, component, message, logged_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                (level.upper(), component, message[:1000], to_iso(ref), to_iso(exp)),
            )
        # Also write rolling daily log file tagged by date so purge_expired deletes old files
        log_file = self.logs_dir / f"trace24-{ref.strftime('%Y-%m-%d')}.log"
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(f"{to_iso(ref)} [{level.upper()}] {component}: {message[:500]}\n")

    def get_http_cache(self, cache_key: str, now: datetime | None = None) -> str | None:
        ref_iso = to_iso(now or utc_now()) or ""
        with self._lock, self._connect(self.market_db_path) as conn:
            row = conn.execute(
                "SELECT body_text, expires_at FROM http_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] <= ref_iso:
                conn.execute("DELETE FROM http_cache WHERE cache_key = ?", (cache_key,))
                return None
            return str(row["body_text"])

    def set_http_cache(
        self,
        cache_key: str,
        source_id: str,
        body_text: str,
        ttl_minutes: int = 30,
        now: datetime | None = None,
    ) -> None:
        ref = now or utc_now()
        # Never cache longer than 7 days
        max_exp = compute_expiration(ref, RETENTION_DAYS)
        ttl_exp = min(max_exp, ref + timedelta(minutes=max(1, ttl_minutes)))
        with self._lock, self._connect(self.market_db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO http_cache(cache_key, source_id, cached_at, expires_at, body_text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cache_key, source_id, to_iso(ref), to_iso(ttl_exp), body_text),
            )
        # Mirror metadata marker in ephemeral_cache dir if needed for file-based cache audits
        cache_file = self.cache_dir / f"{hashlib.sha256(cache_key.encode()).hexdigest()[:16]}.json"
        cache_file.write_text(
            json.dumps({"source_id": source_id, "cached_at": to_iso(ref), "expires_at": to_iso(ttl_exp)}),
            encoding="utf-8",
        )

    # ------------------------------------------------------------------
    # Raw items, normalized events & dedupe (7-day store)
    # ------------------------------------------------------------------
    def insert_raw_item(
        self,
        item_id: str,
        source_id: str,
        category: str,
        dedupe_hash: str,
        payload: dict[str, Any],
        ticker: str | None = None,
        title: str | None = None,
        url: str | None = None,
        published_at: str | None = None,
        retrieved_at: datetime | None = None,
    ) -> bool:
        ref = retrieved_at or utc_now()
        exp = compute_expiration(ref, RETENTION_DAYS)
        with self._lock, self._connect(self.market_db_path) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO raw_items(
                    id, source_id, category, dedupe_hash, ticker, title, url,
                    published_at, retrieved_at, expires_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id, source_id, category, dedupe_hash, ticker, title, url,
                    published_at, to_iso(ref), to_iso(exp), json.dumps(payload),
                ),
            )
            return cur.rowcount > 0

    def event_exists(self, dedupe_hash: str) -> bool:
        with self._lock, self._connect(self.market_db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM normalized_events WHERE dedupe_hash = ? LIMIT 1",
                (dedupe_hash,),
            ).fetchone()
            return row is not None

    def insert_normalized_event(self, event: dict[str, Any], now: datetime | None = None) -> bool:
        """Insert a normalized event; drops duplicates already in the 7-day store."""
        ref = now or parse_iso(event.get("retrieved_at")) or utc_now()
        exp = compute_expiration(ref, RETENTION_DAYS)
        with self._lock, self._connect(self.market_db_path) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO normalized_events(
                    event_id, dedupe_hash, event_type, ticker, asset_class, source_id,
                    reliability_tier, title, summary, url, event_time, retrieved_at,
                    expires_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event["dedupe_hash"],
                    event["event_type"],
                    event.get("ticker"),
                    event.get("asset_class"),
                    event["source_id"],
                    event["reliability_tier"],
                    event["title"],
                    event.get("summary", ""),
                    event["url"],
                    event["event_time"],
                    to_iso(ref),
                    to_iso(exp),
                    json.dumps(event.get("metadata", {})),
                ),
            )
            return cur.rowcount > 0

    def list_events(
        self,
        since: datetime | None = None,
        ticker: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if since is not None:
            clauses.append("event_time >= ?")
            params.append(to_iso(since))
        if ticker:
            clauses.append("UPPER(ticker) = UPPER(?)")
            params.append(ticker)
        params.append(limit)
        sql = f"SELECT * FROM normalized_events WHERE {' AND '.join(clauses)} ORDER BY event_time DESC LIMIT ?"
        with self._lock, self._connect(self.market_db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["metadata"] = json.loads(d.pop("metadata_json"))
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # Market snapshots (current window only — NO 20-200d baseline history stored!)
    # ------------------------------------------------------------------
    def insert_market_snapshot(self, snap: dict[str, Any], now: datetime | None = None) -> None:
        ref = now or parse_iso(snap.get("retrieved_at")) or utc_now()
        exp = compute_expiration(ref, RETENTION_DAYS)
        # Ensure raw 20-200d historical series are NEVER persisted in indicators_json (§3)
        indicators = {
            k: v
            for k, v in (snap.get("indicators") or {}).items()
            if k not in {"raw_history", "ohlcv_lookback", "historical_bars"}
        }
        with self._lock, self._connect(self.market_db_path) as conn:
            conn.execute(
                """
                INSERT INTO market_snapshots(
                    ticker, asset_name, asset_class, venue, source_id, redistribution_allowed,
                    price, currency, change_24h_pct, volume_24h_usd, market_cap_usd,
                    data_as_of, retrieved_at, expires_at, indicators_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap["ticker"].upper(),
                    snap["asset_name"],
                    snap["asset_class"],
                    snap["venue"],
                    snap["source_id"],
                    1 if snap.get("redistribution_allowed", False) else 0,
                    snap.get("price"),
                    snap.get("currency", "USD"),
                    snap.get("change_24h_pct"),
                    snap.get("volume_24h_usd"),
                    snap.get("market_cap_usd"),
                    snap["data_as_of"],
                    to_iso(ref),
                    to_iso(exp),
                    json.dumps(indicators),
                ),
            )

    def list_market_snapshots(
        self,
        ticker: str | None = None,
        since: datetime | None = None,
        after_strict: datetime | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if ticker:
            clauses.append("UPPER(ticker) = UPPER(?)")
            params.append(ticker)
        if since is not None:
            clauses.append("data_as_of >= ?")
            params.append(to_iso(since))
        if after_strict is not None:
            clauses.append("data_as_of > ?")
            params.append(to_iso(after_strict))
        params.append(limit)
        sql = f"SELECT * FROM market_snapshots WHERE {' AND '.join(clauses)} ORDER BY data_as_of ASC LIMIT ?"
        with self._lock, self._connect(self.market_db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["redistribution_allowed"] = bool(d["redistribution_allowed"])
                d["indicators"] = json.loads(d.pop("indicators_json"))
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # Signals & immutable thesis revisions
    # ------------------------------------------------------------------
    @staticmethod
    def _thesis_hash(record: dict[str, Any]) -> str:
        core = {
            "summary": record.get("summary"),
            "direction": record.get("direction"),
            "catalyst": record.get("catalyst"),
            "published_at": record.get("published_at"),
            "reference_price": record.get("reference_price"),
        }
        return hashlib.sha256(json.dumps(core, sort_keys=True).encode("utf-8")).hexdigest()

    def save_signal(self, record: dict[str, Any], feed_bucket: str = "daily_brief") -> None:
        """Validate against §10 schema and store signal without mutating an existing original thesis."""
        assert_valid_signal_record(record, require_sources=True)
        thesis_hash = self._thesis_hash(record)
        with self._lock, self._connect(self.market_db_path) as conn:
            existing = conn.execute(
                "SELECT original_thesis_hash, record_json FROM signals WHERE id = ?",
                (record["id"],),
            ).fetchone()
            if existing is not None:
                # Never overwrite original published thesis fields (§12)
                if existing["original_thesis_hash"] != thesis_hash:
                    raise ValueError(
                        f"Cannot mutate original published thesis for signal {record['id']}; "
                        "use append_signal_revision() instead (§12)."
                    )
            conn.execute(
                """
                INSERT OR REPLACE INTO signals(
                    id, ticker, asset_class, feed_bucket, published_at, data_as_of, expires_at,
                    opportunity_score, risk_score, classification, direction, confidence,
                    evaluation, original_thesis_hash, record_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["id"],
                    record["asset"]["ticker"].upper(),
                    record["asset"]["class"],
                    feed_bucket,
                    record["published_at"],
                    record["data_as_of"],
                    record["expires_at"],
                    float(record["opportunity_score"]),
                    float(record["risk_score"]),
                    record["classification"],
                    record["direction"],
                    record["confidence"],
                    record["evaluation"],
                    thesis_hash,
                    json.dumps(record),
                ),
            )

    def append_signal_revision(
        self,
        signal_id: str,
        reason: str,
        new_classification: str | None = None,
        new_feed_bucket: str | None = None,
        contradicting_evidence: str | None = None,
        source_ref: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Append an immutable revision entry (e.g. Invalidated) without altering original thesis."""
        ref = now or utc_now()
        with self._lock, self._connect(self.market_db_path) as conn:
            row = conn.execute("SELECT * FROM signals WHERE id = ?", (signal_id,)).fetchone()
            if not row:
                return None
            record = json.loads(row["record_json"])
            revision = {
                "timestamp": to_iso(ref),
                "previous_classification": record["classification"],
                "new_classification": new_classification or record["classification"],
                "reason": reason,
            }
            if source_ref:
                revision["source"] = source_ref
                if source_ref not in record["sources"]:
                    record["sources"].append(source_ref)
            record["revisions"].append(revision)
            if contradicting_evidence:
                record["contradicting"].append(contradicting_evidence)
            if new_classification:
                record["classification"] = new_classification
            bucket = new_feed_bucket or row["feed_bucket"]
            if new_classification == "Invalidated":
                bucket = "risk_alerts"
            assert_valid_signal_record(record, require_sources=True)
            conn.execute(
                """
                UPDATE signals
                SET classification = ?, feed_bucket = ?, record_json = ?
                WHERE id = ?
                """,
                (record["classification"], bucket, json.dumps(record), signal_id),
            )
            return record

    def update_signal_evaluation_status(self, signal_id: str, status: str) -> None:
        with self._lock, self._connect(self.market_db_path) as conn:
            row = conn.execute("SELECT record_json FROM signals WHERE id = ?", (signal_id,)).fetchone()
            if not row:
                return
            record = json.loads(row["record_json"])
            record["evaluation"] = status
            assert_valid_signal_record(record, require_sources=True)
            conn.execute(
                "UPDATE signals SET evaluation = ?, record_json = ? WHERE id = ?",
                (status, json.dumps(record), signal_id),
            )

    def list_signals(
        self,
        feed_bucket: str | None = None,
        ticker: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if feed_bucket:
            clauses.append("feed_bucket = ?")
            params.append(feed_bucket)
        if ticker:
            clauses.append("UPPER(ticker) = UPPER(?)")
            params.append(ticker)
        params.append(limit)
        sql = f"SELECT feed_bucket, record_json FROM signals WHERE {' AND '.join(clauses)} ORDER BY published_at DESC, opportunity_score DESC LIMIT ?"
        with self._lock, self._connect(self.market_db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
            result = []
            for r in rows:
                rec = json.loads(r["record_json"])
                rec["_feed_bucket"] = r["feed_bucket"]
                result.append(rec)
            return result

    def get_signal(self, signal_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect(self.market_db_path) as conn:
            row = conn.execute("SELECT feed_bucket, record_json FROM signals WHERE id = ?", (signal_id,)).fetchone()
            if not row:
                return None
            rec = json.loads(row["record_json"])
            rec["_feed_bucket"] = row["feed_bucket"]
            return rec

    # ------------------------------------------------------------------
    # Daily briefs, source health, evaluations
    # ------------------------------------------------------------------
    def save_daily_brief(self, brief: dict[str, Any], now: datetime | None = None) -> None:
        ref = now or parse_iso(brief.get("generated_at")) or utc_now()
        exp = compute_expiration(ref, RETENTION_DAYS)
        with self._lock, self._connect(self.market_db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_briefs(brief_id, date_key, generated_at, expires_at, brief_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (brief["brief_id"], brief["date_key"], to_iso(ref), to_iso(exp), json.dumps(brief)),
            )

    def get_latest_daily_brief(self) -> dict[str, Any] | None:
        with self._lock, self._connect(self.market_db_path) as conn:
            row = conn.execute(
                "SELECT brief_json FROM daily_briefs ORDER BY generated_at DESC LIMIT 1"
            ).fetchone()
            return json.loads(row["brief_json"]) if row else None

    def list_daily_briefs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock, self._connect(self.market_db_path) as conn:
            rows = conn.execute(
                "SELECT brief_json FROM daily_briefs ORDER BY generated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [json.loads(r["brief_json"]) for r in rows]

    def record_source_health(
        self,
        source_id: str,
        category: str,
        status: str,
        item_count: int = 0,
        latency_ms: float | None = None,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> None:
        ref = now or utc_now()
        exp = compute_expiration(ref, RETENTION_DAYS)
        with self._lock, self._connect(self.market_db_path) as conn:
            conn.execute(
                """
                INSERT INTO source_health(
                    source_id, category, status, item_count, latency_ms,
                    error_message, checked_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (source_id, category, status, item_count, latency_ms, error_message, to_iso(ref), to_iso(exp)),
            )

    def list_source_health(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect(self.market_db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM source_health ORDER BY checked_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_signal_evaluation(self, ev: dict[str, Any], now: datetime | None = None) -> None:
        ref = now or parse_iso(ev.get("evaluated_at")) or utc_now()
        exp = compute_expiration(ref, RETENTION_DAYS)
        with self._lock, self._connect(self.market_db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO signal_evaluations(
                    eval_id, signal_id, horizon_label, evaluated_at, reference_price,
                    observed_price, asset_return_pct, benchmark_ticker, benchmark_return_pct,
                    relative_return_pct, mfe_pct, mae_pct, direction_correct, status,
                    expires_at, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev["eval_id"], ev["signal_id"], ev["horizon_label"], ev["evaluated_at"],
                    ev.get("reference_price"), ev.get("observed_price"), ev.get("asset_return_pct"),
                    ev.get("benchmark_ticker"), ev.get("benchmark_return_pct"),
                    ev.get("relative_return_pct"), ev.get("mfe_pct"), ev.get("mae_pct"),
                    None if ev.get("direction_correct") is None else (1 if ev["direction_correct"] else 0),
                    ev["status"], to_iso(exp), json.dumps(ev.get("details", {})),
                ),
            )

    def list_signal_evaluations(self, signal_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock, self._connect(self.market_db_path) as conn:
            if signal_id:
                rows = conn.execute(
                    "SELECT * FROM signal_evaluations WHERE signal_id = ? ORDER BY evaluated_at DESC LIMIT ?",
                    (signal_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM signal_evaluations ORDER BY evaluated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = json.loads(d.pop("details_json"))
                if d["direction_correct"] is not None:
                    d["direction_correct"] = bool(d["direction_correct"])
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # Persistent store (ZERO market data — settings, AI ledger, aggregate stats)
    # ------------------------------------------------------------------
    def save_setting(self, key: str, value: Any) -> None:
        with self._lock, self._connect(self.persistent_db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), to_iso(utc_now())),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect(self.persistent_db_path) as conn:
            row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
            return json.loads(row["value_json"]) if row else default

    def record_ai_usage(
        self,
        date_key: str,
        provider: str,
        model: str,
        analyst_role: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        recorded_at: str,
    ) -> None:
        with self._lock, self._connect(self.persistent_db_path) as conn:
            conn.execute(
                """
                INSERT INTO ai_usage_ledger(
                    date_key, provider, model, analyst_role, input_tokens,
                    output_tokens, cost_usd, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (date_key, provider, model, analyst_role, input_tokens, output_tokens, cost_usd, recorded_at),
            )

    def get_daily_ai_spend(self, date_key: str) -> float:
        with self._lock, self._connect(self.persistent_db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM ai_usage_ledger WHERE date_key = ?",
                (date_key,),
            ).fetchone()
            return float(row["total"]) if row else 0.0

    def get_daily_ai_breakdown(self, date_key: str) -> list[dict[str, Any]]:
        with self._lock, self._connect(self.persistent_db_path) as conn:
            rows = conn.execute(
                """
                SELECT provider, model, analyst_role, COUNT(*) AS calls,
                       SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                       SUM(cost_usd) AS cost_usd
                FROM ai_usage_ledger
                WHERE date_key = ?
                GROUP BY provider, model, analyst_role
                """,
                (date_key,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_aggregate_evaluation_stats(self, stats: dict[str, Any], stat_key: str = "overall") -> None:
        """Persist ONLY aggregate counts & rates (zero market data, per §4)."""
        with self._lock, self._connect(self.persistent_db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO aggregate_evaluation_stats(
                    stat_key, total_signals, scored_signals, expired_signals,
                    invalidated_signals, direction_hits, avg_relative_return_pct,
                    avg_mfe_pct, avg_mae_pct, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stat_key,
                    int(stats.get("total_signals", 0)),
                    int(stats.get("scored_signals", 0)),
                    int(stats.get("expired_signals", 0)),
                    int(stats.get("invalidated_signals", 0)),
                    int(stats.get("direction_hits", 0)),
                    float(stats.get("avg_relative_return_pct", 0.0)),
                    float(stats.get("avg_mfe_pct", 0.0)),
                    float(stats.get("avg_mae_pct", 0.0)),
                    to_iso(utc_now()),
                ),
            )

    def get_aggregate_evaluation_stats(self, stat_key: str = "overall") -> dict[str, Any]:
        with self._lock, self._connect(self.persistent_db_path) as conn:
            row = conn.execute(
                "SELECT * FROM aggregate_evaluation_stats WHERE stat_key = ?",
                (stat_key,),
            ).fetchone()
            if not row:
                return {
                    "stat_key": stat_key,
                    "total_signals": 0,
                    "scored_signals": 0,
                    "expired_signals": 0,
                    "invalidated_signals": 0,
                    "direction_hits": 0,
                    "direction_accuracy_pct": None,
                    "invalidation_rate_pct": None,
                    "avg_relative_return_pct": 0.0,
                    "avg_mfe_pct": 0.0,
                    "avg_mae_pct": 0.0,
                    "label": "Hypothetical research evaluation — not actual trading returns (§12).",
                }
            d = dict(row)
            scored = d["scored_signals"]
            total = d["total_signals"]
            d["direction_accuracy_pct"] = round((d["direction_hits"] / scored) * 100.0, 2) if scored > 0 else None
            d["invalidation_rate_pct"] = round((d["invalidated_signals"] / total) * 100.0, 2) if total > 0 else None
            d["label"] = "Hypothetical research evaluation — not actual trading returns (§12)."
            return d

    # ------------------------------------------------------------------
    # Strict 7-day rolling expiration & physical purge (§4)
    # ------------------------------------------------------------------
    def purge_expired(self, now: datetime | None = None) -> dict[str, Any]:
        """Physically delete all market intelligence, signals, caches, and logs older than 7 days."""
        ref = now or utc_now()
        cutoff_iso = to_iso(ref) or ""
        counts: dict[str, int] = {}
        tables = [
            "raw_items",
            "normalized_events",
            "market_snapshots",
            "signals",
            "signal_evaluations",
            "daily_briefs",
            "source_health",
            "http_cache",
            "ephemeral_logs",
        ]
        with self._lock:
            with self._connect(self.market_db_path) as conn:
                for tbl in tables:
                    cur = conn.execute(f"DELETE FROM {tbl} WHERE expires_at <= ?", (cutoff_iso,))
                    counts[tbl] = cur.rowcount
                conn.commit()
                # Truncate WAL and physically reclaim deleted pages so expired data cannot linger
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.execute("VACUUM;")

            # Purge expired file-based cache entries
            cache_files_removed = 0
            for f in self.cache_dir.glob("*.json"):
                try:
                    meta = json.loads(f.read_text(encoding="utf-8"))
                    if str(meta.get("expires_at", "")) <= cutoff_iso:
                        f.unlink(missing_ok=True)
                        cache_files_removed += 1
                except Exception:
                    f.unlink(missing_ok=True)
                    cache_files_removed += 1
            counts["ephemeral_cache_files"] = cache_files_removed

            # Purge ephemeral log files older than 7 days
            log_files_removed = 0
            cutoff_date = (ref - timedelta(days=RETENTION_DAYS)).date()
            for f in self.logs_dir.glob("trace24-*.log"):
                try:
                    date_part = f.stem.replace("trace24-", "")
                    fdate = datetime.strptime(date_part, "%Y-%m-%d").date()
                    if fdate <= cutoff_date:
                        f.unlink(missing_ok=True)
                        log_files_removed += 1
                except Exception:
                    pass
            counts["ephemeral_log_files"] = log_files_removed

        return {
            "purged_at": cutoff_iso,
            "retention_days": RETENTION_DAYS,
            "deleted_counts": counts,
            "total_deleted": sum(counts.values()),
        }
