"""Feeds Engine (§11): In-app Ticker, Daily Brief, Risk Alerts, RSS 2.0 XML, and JSON Feed 1.1."""

from __future__ import annotations

import email.utils
import json
import xml.etree.ElementTree as ET
from typing import Any

from trace24.adapters.registry import get_redistribution_map
from trace24.security import MANDATORY_NOTICE, strip_non_redistributable_for_feed
from trace24.time_utils import parse_iso, to_iso, utc_now


def format_ticker_line(record: dict[str, Any], rank: int | None = None) -> str:
    """Exact §11 ticker format: `[rank] TICKER · direction · confidence · opp/risk · one-line catalyst`."""
    rank_label = f"[{rank}]" if rank is not None else "[ALERT]"
    ticker = record["asset"]["ticker"]
    direction = record["direction"]
    confidence = record["confidence"]
    opp = int(round(float(record["opportunity_score"])))
    risk = int(round(float(record["risk_score"])))
    catalyst = str((record.get("catalyst") or {}).get("summary") or "").replace("\n", " ").strip()
    if len(catalyst) > 120:
        catalyst = catalyst[:117].rstrip() + "..."
    return f"{rank_label} {ticker} · {direction} · {confidence} · {opp}/{risk} · {catalyst}"


def build_in_app_ticker(
    targets: list[dict[str, Any]],
    risk_alerts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build expandable in-app ticker items with stable IDs."""
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for idx, rec in enumerate(targets, start=1):
        if rec["id"] in seen_ids:
            continue
        seen_ids.add(rec["id"])
        items.append(
            {
                "id": rec["id"],
                "bucket": "daily_brief",
                "rank": idx,
                "ticker_line": format_ticker_line(rec, rank=idx),
                "record": rec,
            }
        )

    for rec in risk_alerts:
        if rec["id"] in seen_ids:
            continue
        seen_ids.add(rec["id"])
        items.append(
            {
                "id": rec["id"],
                "bucket": "risk_alerts",
                "rank": None,
                "ticker_line": format_ticker_line(rec, rank=None),
                "record": rec,
            }
        )

    return items


def _prepare_public_feed_records(
    records: list[dict[str, Any]],
    strip_non_redistributable: bool = True,
) -> list[dict[str, Any]]:
    red_map = get_redistribution_map()
    if not strip_non_redistributable:
        return records
    return [strip_non_redistributable_for_feed(r, red_map) for r in records]


def generate_rss_2_0(
    cfg: dict[str, Any],
    targets: list[dict[str, Any]],
    risk_alerts: list[dict[str, Any]],
    brief: dict[str, Any] | None = None,
) -> str:
    """Generate valid RSS 2.0 XML with stable GUIDs, §5 licence redaction, and mandatory §1 notice."""
    feed_cfg = cfg.get("feeds", {})
    base_url = str(feed_cfg.get("public_url", "http://127.0.0.1:8724")).rstrip("/")
    title = str(feed_cfg.get("title", "TRACE24 Market Research Intelligence"))
    strip_flag = bool(feed_cfg.get("strip_non_redistributable_raw_values", True))

    pub_targets = _prepare_public_feed_records(targets, strip_flag)
    pub_alerts = _prepare_public_feed_records(risk_alerts, strip_flag)

    rss = ET.Element("rss", attrib={"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "link").text = base_url
    ET.SubElement(channel, "description").text = (
        f"TRACE24 Daily Brief & Risk Alerts. {MANDATORY_NOTICE}"
    )
    ET.SubElement(channel, "language").text = "en-us"
    ET.SubElement(channel, "lastBuildDate").text = email.utils.format_datetime(utc_now())

    # If fewer than 3 targets passed, include a transparent Daily Brief status item (§8)
    if brief and brief.get("no_strong_signals"):
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = f"Daily Brief ({brief['date_key']}): No strong signals today"
        ET.SubElement(item, "guid", attrib={"isPermaLink": "false"}).text = f"trace24:{brief['brief_id']}:nosignal"
        ET.SubElement(item, "link").text = f"{base_url}/#targets"
        ET.SubElement(item, "pubDate").text = email.utils.format_datetime(
            parse_iso(brief.get("generated_at")) or utc_now()
        )
        ET.SubElement(item, "description").text = (
            f"{brief.get('no_signal_reason', 'No strong signals today.')}\n\n{MANDATORY_NOTICE}"
        )

    seen_ids: set[str] = set()
    entries: list[tuple[str, int | None, dict[str, Any]]] = [
        ("Daily Brief", idx, r) for idx, r in enumerate(pub_targets, start=1)
    ] + [("Risk Alert", None, r) for r in pub_alerts]

    for category, rank, rec in entries:
        if rec["id"] in seen_ids:
            continue
        seen_ids.add(rec["id"])
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = format_ticker_line(rec, rank=rank)
        ET.SubElement(item, "guid", attrib={"isPermaLink": "false"}).text = rec["id"]
        ET.SubElement(item, "link").text = f"{base_url}/#signal/{rec['id']}"
        ET.SubElement(item, "category").text = category
        ET.SubElement(item, "pubDate").text = email.utils.format_datetime(
            parse_iso(rec.get("published_at")) or utc_now()
        )

        src_lines = "\n".join(f"- {s['title']} ({s['url']})" for s in rec.get("sources", []))
        inv_lines = "\n".join(f"- {x}" for x in rec.get("invalidation", []))
        desc = (
            f"{rec['summary']}\n\n"
            f"Classification: {rec['classification']} | Direction: {rec['direction']} | "
            f"Opportunity: {rec['opportunity_score']}/100 | Risk: {rec['risk_score']}/100 | "
            f"Confidence: {rec['confidence']}\n"
            f"Invalidation:\n{inv_lines}\n\n"
            f"Sources:\n{src_lines}\n\n"
            f"Notice: {MANDATORY_NOTICE}"
        )
        ET.SubElement(item, "description").text = desc

    ET.indent(rss, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(rss, encoding="unicode")


def generate_json_feed_1_1(
    cfg: dict[str, Any],
    targets: list[dict[str, Any]],
    risk_alerts: list[dict[str, Any]],
    brief: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate valid JSON Feed 1.1 with stable IDs, §5 licence redaction, and mandatory §1 notice."""
    feed_cfg = cfg.get("feeds", {})
    base_url = str(feed_cfg.get("public_url", "http://127.0.0.1:8724")).rstrip("/")
    title = str(feed_cfg.get("title", "TRACE24 Market Research Intelligence"))
    strip_flag = bool(feed_cfg.get("strip_non_redistributable_raw_values", True))

    pub_targets = _prepare_public_feed_records(targets, strip_flag)
    pub_alerts = _prepare_public_feed_records(risk_alerts, strip_flag)

    items: list[dict[str, Any]] = []
    if brief and brief.get("no_strong_signals"):
        items.append(
            {
                "id": f"trace24:{brief['brief_id']}:nosignal",
                "url": f"{base_url}/#targets",
                "title": f"Daily Brief ({brief['date_key']}): No strong signals today",
                "content_text": f"{brief.get('no_signal_reason')}\n\n{MANDATORY_NOTICE}",
                "date_published": brief.get("generated_at") or to_iso(utc_now()),
                "tags": ["daily-brief", "no-signal"],
            }
        )

    seen_ids: set[str] = set()
    entries: list[tuple[str, int | None, dict[str, Any]]] = [
        ("daily-brief", idx, r) for idx, r in enumerate(pub_targets, start=1)
    ] + [("risk-alert", None, r) for r in pub_alerts]

    for tag, rank, rec in entries:
        if rec["id"] in seen_ids:
            continue
        seen_ids.add(rec["id"])
        items.append(
            {
                "id": rec["id"],
                "url": f"{base_url}/#signal/{rec['id']}",
                "title": format_ticker_line(rec, rank=rank),
                "content_text": f"{rec['summary']}\n\n{MANDATORY_NOTICE}",
                "date_published": rec["published_at"],
                "tags": [tag, rec["asset"]["class"], rec["direction"], rec["classification"].lower().replace(" ", "-")],
                "_trace24": rec,
            }
        )

    return {
        "version": "https://jsonfeed.org/version/1.1",
        "title": title,
        "home_page_url": base_url,
        "feed_url": f"{base_url}/feeds/feed.json",
        "description": f"TRACE24 Daily Brief & Risk Alerts. {MANDATORY_NOTICE}",
        "items": items,
    }


def serialize_json_feed(feed_obj: dict[str, Any]) -> str:
    return json.dumps(feed_obj, indent=2, ensure_ascii=False)
