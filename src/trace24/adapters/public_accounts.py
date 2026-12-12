"""Target public account adapters: Bluesky Public AppView API & GitHub Protocol Releases Atom."""

from __future__ import annotations

import hashlib
import json
import urllib.parse
from datetime import datetime, timedelta
from typing import Any

from trace24.adapters.base import BaseSourceAdapter, SourceSpec
from trace24.adapters.news import infer_ticker_and_class, parse_rss_or_atom
from trace24.security import sanitize_untrusted_text
from trace24.time_utils import parse_iso, to_iso, utc_now


class BlueskyTargetAccountAdapter(BaseSourceAdapter):
    """Official Bluesky Public AppView API (unauthenticated AT Protocol public reads)."""

    spec = SourceSpec(
        source_id="bluesky_accounts",
        name="Bluesky Public AppView API",
        category="target_accounts",
        reliability_tier="social",
        freshness_limit_minutes=180,
        rate_limit_rps=2.0,
        rate_limit_description="CDN-cached public read API (~3,000 req/5m IP guideline)",
        cost="Free (no API key)",
        licence_terms="Official AT Protocol public read API; link + attribution to original public post.",
        redistribution_allowed=True,
        attribution_required=True,
        attribution_text="Bluesky Public Post",
        homepage_url="https://public.api.bsky.app/",
    )

    def fetch_accounts(
        self,
        accounts: list[dict[str, str]],
        known_tickers: set[str] | None = None,
        window_hours: int = 24,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref = now or utc_now()
        cutoff = ref - timedelta(hours=window_hours)
        events: list[dict[str, Any]] = []

        for acct in accounts:
            if str(acct.get("platform", "")).lower() != "bluesky":
                continue
            handle = str(acct.get("handle") or "").strip().lstrip("@")
            if not handle:
                continue
            actor_q = urllib.parse.quote(handle, safe="")
            url = f"https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?actor={actor_q}&limit=10"
            try:
                raw = self._http_get(url, cache_ttl_minutes=15)
                data = json.loads(raw)
                feed = data.get("feed") or []
                for entry in feed:
                    post = entry.get("post") or {}
                    rec = post.get("record") or {}
                    text_raw = rec.get("text") or ""
                    created_at = parse_iso(rec.get("createdAt"))
                    if not text_raw or not created_at or created_at < cutoff:
                        continue
                    cleaned, flags = sanitize_untrusted_text(text_raw, max_len=320)
                    uri = str(post.get("uri") or "")
                    rkey = uri.rsplit("/", 1)[-1] if "/" in uri else ""
                    post_url = f"https://bsky.app/profile/{handle}/post/{rkey}" if rkey else f"https://bsky.app/profile/{handle}"
                    tk, cls = infer_ticker_and_class(cleaned, known_tickers)
                    d_hash = hashlib.sha256(f"bsky|{handle}|{post_url}".encode("utf-8")).hexdigest()[:32]
                    events.append(
                        {
                            "event_id": f"evt-{d_hash[:16]}",
                            "dedupe_hash": d_hash,
                            "event_type": "target_account_post",
                            "ticker": tk,
                            "asset_class": cls,
                            "source_id": self.spec.source_id,
                            "reliability_tier": "social",
                            "title": f"@{handle}: {cleaned[:140]}",
                            "summary": cleaned,
                            "url": post_url,
                            "event_time": to_iso(created_at),
                            "retrieved_at": to_iso(ref),
                            "metadata": {
                                "account_handle": handle,
                                "account_label": acct.get("label", handle),
                                "platform": "bluesky",
                                # §5: Follower counts / popularity are NOT verification
                                "unverified_social_note": "Social post only; not independent verification (§5).",
                                "injection_flags": flags,
                            },
                        }
                    )
            except Exception:
                continue

        return {"item_count": len(events), "events": events, "snapshots": []}


class GitHubReleasesAdapter(BaseSourceAdapter):
    """Official GitHub public repository Releases Atom feeds for protocol/project teams."""

    spec = SourceSpec(
        source_id="github_releases",
        name="GitHub Protocol Releases Atom",
        category="target_accounts",
        reliability_tier="primary",
        freshness_limit_minutes=360,
        rate_limit_rps=1.0,
        rate_limit_description="Standard public Atom feed polling (cached 30m)",
        cost="Free (no API key)",
        licence_terms="Official public repository release feeds; link + attribution.",
        redistribution_allowed=True,
        attribution_required=True,
        attribution_text="GitHub Releases",
        homepage_url="https://github.com/",
    )

    def fetch_accounts(
        self,
        accounts: list[dict[str, str]],
        known_tickers: set[str] | None = None,
        window_hours: int = 24,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref = now or utc_now()
        events: list[dict[str, Any]] = []
        for acct in accounts:
            if str(acct.get("platform", "")).lower() != "github":
                continue
            repo = str(acct.get("handle") or "").strip().strip("/")
            if "/" not in repo:
                continue
            url = f"https://github.com/{repo}/releases.atom"
            try:
                xml_text = self._http_get(url, cache_ttl_minutes=30)
                parsed = parse_rss_or_atom(
                    xml_text,
                    source_id=self.spec.source_id,
                    reliability_tier="primary",
                    event_type="protocol_release",
                    known_tickers=known_tickers,
                    window_hours=window_hours,
                    now=ref,
                )
                for ev in parsed:
                    if not ev.get("ticker") and acct.get("ticker"):
                        ev["ticker"] = str(acct["ticker"]).upper()
                        ev["asset_class"] = acct.get("asset_class", "crypto")
                    ev["metadata"]["account_handle"] = repo
                    ev["metadata"]["platform"] = "github"
                events.extend(parsed)
            except Exception:
                continue

        return {"item_count": len(events), "events": events, "snapshots": []}
