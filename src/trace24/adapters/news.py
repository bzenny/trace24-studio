"""News & regulatory filing adapters: SEC EDGAR, Federal Reserve RSS, CoinDesk RSS, CNBC RSS."""

from __future__ import annotations

import email.utils
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any

from trace24.adapters.base import BaseSourceAdapter, SourceSpec
from trace24.security import sanitize_untrusted_text
from trace24.time_utils import UTC, parse_iso, to_iso, utc_now

# Common ticker -> SEC CIK map for direct 8-K & Form 4 primary-source lookups via data.sec.gov
TICKER_TO_CIK: dict[str, str] = {
    "AAPL": "0000320193",
    "MSFT": "0000789019",
    "NVDA": "0001045810",
    "AMZN": "0001018724",
    "GOOGL": "0001652044",
    "META": "0001326801",
    "TSLA": "0001318605",
    "AMD": "0000002488",
    "JPM": "0000019617",
    "XOM": "0000034088",
    "COIN": "0001679788",
    "MSTR": "0001050446",
    "PLTR": "0001321655",
}

ASSET_NAME_HINTS: dict[str, tuple[str, str]] = {
    "bitcoin": ("BTC", "crypto"),
    "btc": ("BTC", "crypto"),
    "ethereum": ("ETH", "crypto"),
    "eth": ("ETH", "crypto"),
    "solana": ("SOL", "crypto"),
    "ripple": ("XRP", "crypto"),
    "xrp": ("XRP", "crypto"),
    "dogecoin": ("DOGE", "crypto"),
    "cardano": ("ADA", "crypto"),
    "chainlink": ("LINK", "crypto"),
    "apple": ("AAPL", "equity"),
    "microsoft": ("MSFT", "equity"),
    "nvidia": ("NVDA", "equity"),
    "amazon": ("AMZN", "equity"),
    "alphabet": ("GOOGL", "equity"),
    "google": ("GOOGL", "equity"),
    "meta platforms": ("META", "equity"),
    "tesla": ("TSLA", "equity"),
    "jpmorgan": ("JPM", "equity"),
    "exxon": ("XOM", "equity"),
    "coinbase": ("COIN", "equity"),
    "palantir": ("PLTR", "equity"),
    "microstrategy": ("MSTR", "equity"),
    "strategy inc": ("MSTR", "equity"),
    "federal reserve": ("SPY", "equity"),
    "fomc": ("SPY", "equity"),
    "s&p 500": ("SPY", "equity"),
    "nasdaq": ("QQQ", "equity"),
}


def _dedupe_hash(source_id: str, url: str, title: str) -> str:
    norm = f"{source_id}|{url.strip().lower()}|{title.strip().lower()}"
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def _parse_rss_datetime(raw_dt: str | None, fallback: datetime) -> datetime:
    if not raw_dt:
        return fallback
    txt = raw_dt.strip()
    try:
        dt = email.utils.parsedate_to_datetime(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except Exception:
        pass
    try:
        parsed = parse_iso(txt)
        if parsed:
            return parsed
    except Exception:
        pass
    return fallback


def infer_ticker_and_class(text: str, known_tickers: set[str] | None = None) -> tuple[str | None, str | None]:
    """Deterministically match headline/description against known tickers and asset names."""
    lowered = text.lower()
    for phrase, (tk, cls) in ASSET_NAME_HINTS.items():
        if re.search(rf"\b{re.escape(phrase)}\b", lowered):
            return tk, cls
    if known_tickers:
        for tk in sorted(known_tickers, key=len, reverse=True):
            if len(tk) >= 2 and re.search(rf"(?<![A-Z0-9])\$?{re.escape(tk)}(?![A-Z0-9])", text):
                return tk, None
    return None, None


def parse_rss_or_atom(
    xml_text: str,
    source_id: str,
    reliability_tier: str,
    event_type: str,
    known_tickers: set[str] | None = None,
    window_hours: int = 24,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom XML safely into sanitized normalized events within the temporal window."""
    ref = now or utc_now()
    cutoff = ref - timedelta(hours=window_hours)
    events: list[dict[str, Any]] = []

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    # RSS 2.0 <item> or Atom <entry>
    items = root.findall(".//item")
    is_atom = False
    if not items:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        items = root.findall(".//atom:entry", ns) or root.findall(".//entry")
        is_atom = True

    for elem in items[:40]:
        if is_atom:
            title_raw = _child_text(elem, ["{http://www.w3.org/2005/Atom}title", "title"])
            desc_raw = _child_text(elem, ["{http://www.w3.org/2005/Atom}summary", "summary", "{http://www.w3.org/2005/Atom}content", "content"])
            pub_raw = _child_text(elem, ["{http://www.w3.org/2005/Atom}updated", "updated", "{http://www.w3.org/2005/Atom}published", "published"])
            link = ""
            for l_el in elem.findall("{http://www.w3.org/2005/Atom}link") + elem.findall("link"):
                href = l_el.attrib.get("href")
                if href:
                    link = href.strip()
                    break
        else:
            title_raw = _child_text(elem, ["title"])
            desc_raw = _child_text(elem, ["description", "summary"])
            pub_raw = _child_text(elem, ["pubDate", "{http://purl.org/dc/elements/1.1/}date"])
            link = _child_text(elem, ["link"]).strip()

        title, title_flags = sanitize_untrusted_text(title_raw, max_len=240)
        summary, desc_flags = sanitize_untrusted_text(desc_raw, max_len=480)
        if not title or not link:
            continue

        ev_dt = _parse_rss_datetime(pub_raw, ref)
        if ev_dt < cutoff:
            continue

        tk, cls = infer_ticker_and_class(f"{title} {summary}", known_tickers)
        d_hash = _dedupe_hash(source_id, link, title)
        events.append(
            {
                "event_id": f"evt-{d_hash[:16]}",
                "dedupe_hash": d_hash,
                "event_type": event_type,
                "ticker": tk,
                "asset_class": cls,
                "source_id": source_id,
                "reliability_tier": reliability_tier,
                "title": title,
                "summary": summary,
                "url": link,
                "event_time": to_iso(ev_dt),
                "retrieved_at": to_iso(ref),
                "metadata": {
                    "injection_flags": title_flags + desc_flags,
                    "headline_only_editorial": reliability_tier != "primary",
                },
            }
        )
    return events


def _child_text(elem: ET.Element, tags: list[str]) -> str:
    for tag in tags:
        child = elem.find(tag)
        if child is not None and child.text:
            return child.text
    return ""


class SecEdgarAdapter(BaseSourceAdapter):
    """SEC EDGAR press releases + company 8-K / Form 4 submissions (US Govt Public Domain)."""

    spec = SourceSpec(
        source_id="sec_edgar",
        name="SEC EDGAR Filings & Press Releases",
        category="news",
        reliability_tier="primary",
        freshness_limit_minutes=360,
        rate_limit_rps=5.0,
        rate_limit_description="SEC Fair Access max 10 req/s (throttled to 5 req/s); mandatory User-Agent",
        cost="Free (no API key)",
        licence_terms="US Federal Government Public Domain; redistribution ALLOWED.",
        redistribution_allowed=True,
        attribution_required=False,
        homepage_url="https://www.sec.gov/edgar",
    )

    def fetch_events(
        self,
        tickers: list[str],
        window_hours: int = 24,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref = now or utc_now()
        events: list[dict[str, Any]] = []
        known = {t.upper() for t in tickers}

        # 1. SEC Press Releases RSS
        try:
            rss_xml = self._http_get("https://www.sec.gov/news/pressreleases.rss", cache_ttl_minutes=20)
            events.extend(
                parse_rss_or_atom(
                    rss_xml,
                    source_id=self.spec.source_id,
                    reliability_tier="primary",
                    event_type="regulatory",
                    known_tickers=known,
                    window_hours=window_hours,
                    now=ref,
                )
            )
        except Exception:
            pass

        # 2. Recent 8-K and Form 4 filings for top tracked equities via data.sec.gov JSON
        cutoff_date = (ref - timedelta(hours=max(window_hours, 48))).date()
        for tk in sorted(known)[:5]:
            cik = TICKER_TO_CIK.get(tk)
            if not cik:
                continue
            url = f"https://data.sec.gov/submissions/CIK{cik}.json"
            try:
                raw = self._http_get(url, cache_ttl_minutes=60)
                data = json.loads(raw)
                recent = (data.get("filings") or {}).get("recent") or {}
                forms = recent.get("form") or []
                dates = recent.get("filingDate") or []
                accs = recent.get("accessionNumber") or []
                docs = recent.get("primaryDocument") or []
                descs = recent.get("primaryDocDescription") or []
                for form, fdate, acc, doc, desc in zip(forms[:15], dates[:15], accs[:15], docs[:15], descs[:15]):
                    if form not in {"8-K", "4", "10-Q", "10-K"}:
                        continue
                    try:
                        dt = datetime.strptime(fdate, "%Y-%m-%d").replace(hour=16, minute=0, tzinfo=UTC)
                    except ValueError:
                        continue
                    if dt.date() < cutoff_date:
                        continue
                    acc_clean = acc.replace("-", "")
                    filing_url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc_clean}/{doc}"
                    title, _ = sanitize_untrusted_text(f"{tk} SEC Form {form} filed ({desc or 'corporate filing'})", 200)
                    d_hash = _dedupe_hash(self.spec.source_id, filing_url, title)
                    events.append(
                        {
                            "event_id": f"evt-{d_hash[:16]}",
                            "dedupe_hash": d_hash,
                            "event_type": "sec_filing",
                            "ticker": tk,
                            "asset_class": "equity",
                            "source_id": self.spec.source_id,
                            "reliability_tier": "primary",
                            "title": title,
                            "summary": f"Official SEC EDGAR Form {form} filing for {tk} dated {fdate}.",
                            "url": filing_url,
                            "event_time": to_iso(dt),
                            "retrieved_at": to_iso(ref),
                            "metadata": {"form_type": form, "cik": cik, "accession": acc},
                        }
                    )
            except Exception:
                continue

        return {"item_count": len(events), "events": events, "snapshots": []}


class FederalReserveRssAdapter(BaseSourceAdapter):
    """Federal Reserve press releases RSS (US Govt Public Domain, redistributable)."""

    spec = SourceSpec(
        source_id="federal_reserve_rss",
        name="Federal Reserve Press Releases RSS",
        category="news",
        reliability_tier="primary",
        freshness_limit_minutes=360,
        rate_limit_rps=1.0,
        rate_limit_description="Polite polling (<=1 req/s, cached 30m)",
        cost="Free (no API key)",
        licence_terms="US Federal Government Public Domain; redistribution ALLOWED.",
        redistribution_allowed=True,
        attribution_required=False,
        homepage_url="https://www.federalreserve.gov/feeds/feeds.htm",
    )

    def fetch_events(self, tickers: list[str], window_hours: int = 24, now: datetime | None = None) -> dict[str, Any]:
        ref = now or utc_now()
        xml_text = self._http_get("https://www.federalreserve.gov/feeds/press_all.xml", cache_ttl_minutes=30)
        events = parse_rss_or_atom(
            xml_text,
            source_id=self.spec.source_id,
            reliability_tier="primary",
            event_type="macro_regulatory",
            known_tickers={t.upper() for t in tickers},
            window_hours=window_hours,
            now=ref,
        )
        return {"item_count": len(events), "events": events, "snapshots": []}


class CoinDeskRssAdapter(BaseSourceAdapter):
    """CoinDesk RSS feed (copyrighted editorial — headline + canonical link + attribution only)."""

    spec = SourceSpec(
        source_id="coindesk_rss",
        name="CoinDesk RSS Feed",
        category="news",
        reliability_tier="secondary",
        freshness_limit_minutes=180,
        rate_limit_rps=1.0,
        rate_limit_description="Polite polling (cached 15m)",
        cost="Free (no API key)",
        licence_terms="Copyrighted editorial: headline + canonical URL + attribution only; NO full-text republication.",
        redistribution_allowed=True,
        attribution_required=True,
        attribution_text="CoinDesk",
        homepage_url="https://www.coindesk.com/",
    )

    def fetch_events(self, tickers: list[str], window_hours: int = 24, now: datetime | None = None) -> dict[str, Any]:
        ref = now or utc_now()
        xml_text = self._http_get("https://www.coindesk.com/arc/outboundfeeds/rss/", cache_ttl_minutes=15)
        events = parse_rss_or_atom(
            xml_text,
            source_id=self.spec.source_id,
            reliability_tier="secondary",
            event_type="news",
            known_tickers={t.upper() for t in tickers},
            window_hours=window_hours,
            now=ref,
        )
        # Keep headline-only reference for copyrighted editorial feeds (§5)
        for ev in events:
            ev["summary"] = ev["title"]
        return {"item_count": len(events), "events": events, "snapshots": []}


class CnbcRssAdapter(BaseSourceAdapter):
    """CNBC Top News RSS feed (copyrighted editorial — headline + canonical link + attribution only)."""

    spec = SourceSpec(
        source_id="cnbc_rss",
        name="CNBC Top Financial News RSS",
        category="news",
        reliability_tier="secondary",
        freshness_limit_minutes=180,
        rate_limit_rps=1.0,
        rate_limit_description="Polite polling (cached 15m)",
        cost="Free (no API key)",
        licence_terms="Copyrighted editorial: headline + canonical URL + attribution only; NO full-text republication.",
        redistribution_allowed=True,
        attribution_required=True,
        attribution_text="CNBC",
        homepage_url="https://www.cnbc.com/",
    )

    def fetch_events(self, tickers: list[str], window_hours: int = 24, now: datetime | None = None) -> dict[str, Any]:
        ref = now or utc_now()
        url = "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"
        xml_text = self._http_get(url, cache_ttl_minutes=15)
        events = parse_rss_or_atom(
            xml_text,
            source_id=self.spec.source_id,
            reliability_tier="secondary",
            event_type="news",
            known_tickers={t.upper() for t in tickers},
            window_hours=window_hours,
            now=ref,
        )
        for ev in events:
            ev["summary"] = ev["title"]
        return {"item_count": len(events), "events": events, "snapshots": []}
