"""Source adapter base contract, source register metadata, and polite HTTP client (§5)."""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from trace24.security import TokenBucketRateLimiter, validate_external_url


@dataclass(frozen=True)
class SourceSpec:
    """Verified metadata record for every data source (§5)."""

    source_id: str
    name: str
    category: str  # equity | crypto | news | target_accounts
    reliability_tier: str  # primary | secondary | social
    freshness_limit_minutes: int
    rate_limit_rps: float
    rate_limit_description: str
    cost: str
    licence_terms: str
    redistribution_allowed: bool
    attribution_required: bool = False
    attribution_text: str = ""
    homepage_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "name": self.name,
            "category": self.category,
            "reliability_tier": self.reliability_tier,
            "freshness_limit_minutes": self.freshness_limit_minutes,
            "rate_limit_rps": self.rate_limit_rps,
            "rate_limit_description": self.rate_limit_description,
            "cost": self.cost,
            "licence_terms": self.licence_terms,
            "redistribution_allowed": self.redistribution_allowed,
            "attribution_required": self.attribution_required,
            "attribution_text": self.attribution_text,
            "homepage_url": self.homepage_url,
        }


class BaseSourceAdapter:
    """Base class for all TRACE24 plug-in source adapters."""

    spec: SourceSpec

    def __init__(self, cfg: dict[str, Any], storage: Any) -> None:
        self.cfg = cfg
        self.storage = storage
        self.limiter = TokenBucketRateLimiter(requests_per_second=self.spec.rate_limit_rps, burst=2)
        self.user_agent = str(
            cfg.get("sources", {}).get(
                "sec_user_agent", "TRACE24-Research/1.1 (local-owner@trace24.local)"
            )
        )

    def _http_get(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: float = 6.0,
        cache_ttl_minutes: int = 15,
        use_cache: bool = True,
    ) -> str:
        safe_url = validate_external_url(url)
        cache_key = f"GET:{self.spec.source_id}:{safe_url}"
        if use_cache and self.storage is not None:
            cached = self.storage.get_http_cache(cache_key)
            if cached is not None:
                return cached

        self.limiter.acquire()
        req_headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, application/xml, text/csv, text/xml, */*",
        }
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(safe_url, headers=req_headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")

        if use_cache and self.storage is not None and raw:
            self.storage.set_http_cache(cache_key, self.spec.source_id, raw, ttl_minutes=cache_ttl_minutes)
        return raw

    def _http_post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: float = 12.0,
        cache_ttl_minutes: int = 10,
        use_cache: bool = True,
    ) -> str:
        safe_url = validate_external_url(url)
        body_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
        cache_key = f"POST:{self.spec.source_id}:{safe_url}:{hashlib.sha256(body_bytes).hexdigest()[:16]}"
        if use_cache and self.storage is not None:
            cached = self.storage.get_http_cache(cache_key)
            if cached is not None:
                return cached

        self.limiter.acquire()
        req_headers = {
            "User-Agent": self.user_agent,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(safe_url, data=body_bytes, headers=req_headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")

        if use_cache and self.storage is not None and raw:
            self.storage.set_http_cache(cache_key, self.spec.source_id, raw, ttl_minutes=cache_ttl_minutes)
        return raw

    def run_with_health(self, fn, *args, **kwargs) -> dict[str, Any]:
        """Execute fetch method, measure latency, and record source health transparently."""
        t0 = time.monotonic()
        try:
            result = fn(*args, **kwargs)
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            count = result.get("item_count", 0)
            status = "ok" if count > 0 else "empty"
            if self.storage is not None:
                self.storage.record_source_health(
                    source_id=self.spec.source_id,
                    category=self.spec.category,
                    status=status,
                    item_count=count,
                    latency_ms=latency_ms,
                )
            return {"status": status, "latency_ms": latency_ms, **result}
        except Exception as exc:
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            err_msg = f"{type(exc).__name__}: {exc}"
            if self.storage is not None:
                self.storage.record_source_health(
                    source_id=self.spec.source_id,
                    category=self.spec.category,
                    status="error",
                    item_count=0,
                    latency_ms=latency_ms,
                    error_message=err_msg[:400],
                )
                self.storage.log_event("ERROR", f"adapter.{self.spec.source_id}", err_msg)
            return {
                "status": "error",
                "latency_ms": latency_ms,
                "item_count": 0,
                "snapshots": [],
                "events": [],
                "error": err_msg,
            }
