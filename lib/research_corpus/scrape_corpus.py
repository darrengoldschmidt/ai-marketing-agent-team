"""
Top-level orchestrator for the L2 cycle-fresh research corpus build.

Runs the three V1 scrapers (Reddit / Ads Library / landing pages), assembles
a single ResearchCorpus dict conformant to schemas/ResearchCorpus.schema.json,
writes per-source artifact files for audit, and returns the corpus body.

Failure handling: any individual scraper failure produces a SourceSummary
entry with status='failed' or 'partial' and a failure_reason — the corpus is
still emitted with the working sources. The orchestrator never raises on
per-source failure; only on fundamental misconfiguration (missing seeds).

Public API:
    scrape_corpus(business_id, cycle_id, research_seeds, out_dir,
                  max_ads_queries=8, max_landing_pages=15)
        -> ResearchCorpus dict
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .reddit import fetch_reddit_threads
from .ads_library import fetch_ads_library, download_ad_screenshots
from .landing_pages import fetch_landing_pages


class ScrapeError(RuntimeError):
    pass


def _content_hash(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def scrape_corpus(
    *,
    business_id: str,
    cycle_id: str,
    research_seeds: dict,
    out_dir: Path | str,
    max_ads_queries: int = 8,
    max_landing_pages: int = 15,
    skip_reddit: bool = False,
    download_screenshots: bool = False,
) -> dict:
    """Run all three V1 scrapers and return a ResearchCorpus dict.

    research_seeds: business_profile.research_seeds JSONB shape:
        {
          "direct_competitors": [str, ...],
          "adjacent_market_queries": [str, ...],
          "reddit_subreddits": [str, ...],
          "reddit_query_terms": [str, ...],
          "competitor_landing_urls_manual": [str, ...]
        }

    out_dir: per-cycle scratch directory. Per-scraper subdirs are created.
    """
    if not research_seeds or not isinstance(research_seeds, dict):
        raise ScrapeError("research_seeds is empty — seed the business_profile.research_seeds JSONB first")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    sources: list[dict] = []

    # ── 1. Reddit ────────────────────────────────────────────────────────────
    reddit_threads: list = []
    if skip_reddit:
        sources.append({
            "source": "reddit",
            "status": "skipped",
            "item_count": 0,
            "content_hash": None,
            "artifact_uri": None,
            "failure_reason": "skipped_by_caller",
        })
    else:
        subs = research_seeds.get("reddit_subreddits", []) or []
        terms = research_seeds.get("reddit_query_terms", []) or []
        if not subs or not terms:
            sources.append({
                "source": "reddit",
                "status": "skipped",
                "item_count": 0,
                "content_hash": None,
                "artifact_uri": None,
                "failure_reason": "no_seeds_configured",
            })
        else:
            reddit_dir = out_dir / "reddit"
            reddit_dir.mkdir(parents=True, exist_ok=True)
            threads, rs = fetch_reddit_threads(subs, terms, max_threads_per_query=5, max_comments_per_thread=8)
            reddit_threads = threads
            artifact = reddit_dir / "reddit_threads.json"
            artifact.write_text(json.dumps({"threads": threads, "stats": rs}, indent=2), encoding="utf-8")
            if rs.get("vpn_blocked"):
                status = "failed"
                failure_reason = "vpn_blocked: operator content-filter VPN blocks reddit.com hosts (D-039)"
            elif rs["queries_failed"] > 0 and rs["queries_succeeded"] == 0:
                status = "failed"
                failure_reason = f"all queries failed: {rs['failures'][:3]}"
            elif rs["queries_failed"] > 0:
                status = "partial"
                failure_reason = f"{rs['queries_failed']}/{rs['queries_attempted']} queries failed"
            else:
                status = "ok"
                failure_reason = None
            sources.append({
                "source": "reddit",
                "status": status,
                "item_count": len(threads),
                "content_hash": _content_hash(threads),
                "artifact_uri": "file://" + str(artifact).replace("\\", "/"),
                "failure_reason": failure_reason,
            })

    # ── 2. Meta Ads Library ──────────────────────────────────────────────────
    ads_library_snapshot: list = []
    ads_queries = (
        (research_seeds.get("adjacent_market_queries") or [])
        + (research_seeds.get("direct_competitors") or [])
    )[:max_ads_queries]
    if not ads_queries:
        sources.append({
            "source": "ads_library",
            "status": "skipped",
            "item_count": 0,
            "content_hash": None,
            "artifact_uri": None,
            "failure_reason": "no_seeds_configured",
        })
    else:
        ads_dir = out_dir / "ads_library"
        ads, as_stats = fetch_ads_library(ads_queries, out_dir=ads_dir)
        ads_library_snapshot = ads
        if download_screenshots and ads:
            shots_dir = ads_dir / "screenshots"
            dl_stats = download_ad_screenshots(ads, out_dir=shots_dir)
            as_stats["screenshot_download"] = dl_stats
        artifact = ads_dir / "ads_library.json"
        artifact.write_text(json.dumps({"ads": ads, "stats": as_stats}, indent=2), encoding="utf-8")
        if as_stats["queries_failed"] > 0 and as_stats["queries_succeeded"] == 0:
            status = "failed"
            failure_reason = f"all queries failed: {as_stats['failures'][:3]}"
        elif as_stats["queries_failed"] > 0:
            status = "partial"
            failure_reason = f"{as_stats['queries_failed']}/{as_stats['queries_attempted']} queries failed"
        else:
            status = "ok"
            failure_reason = None
        sources.append({
            "source": "ads_library",
            "status": status,
            "item_count": len(ads),
            "content_hash": _content_hash(ads),
            "artifact_uri": "file://" + str(artifact).replace("\\", "/"),
            "failure_reason": failure_reason,
        })

    # ── 3. Landing pages ─────────────────────────────────────────────────────
    landing_pages_out: list = []
    # URLs from manual seeds. Note: the `landing_url` field on AdsLibraryEntry
    # currently captures the facebook.com page URL (parser limitation — the ad's
    # external CTA URL is JS-rendered behind the "Learn More" button and would
    # require per-ad detail scrapes). For V1 we scrape ONLY the operator's
    # manual list; ad-derived external URLs are a V2 enhancement.
    candidate_urls: list[str] = []
    candidate_urls.extend(research_seeds.get("competitor_landing_urls_manual") or [])
    # Defensive filter: exclude facebook.com / fbcdn.net URLs (firecrawl refuses
    # these AND they're not external landing pages anyway).
    candidate_urls = [
        u for u in candidate_urls
        if u and u.startswith("http")
        and "facebook.com" not in u
        and "fbcdn.net" not in u
        and "instagram.com" not in u
    ]
    if not candidate_urls:
        sources.append({
            "source": "landing_pages",
            "status": "skipped",
            "item_count": 0,
            "content_hash": None,
            "artifact_uri": None,
            "failure_reason": "no_seeds_configured",
        })
    else:
        lp_dir = out_dir / "landing_pages"
        pages, lp_stats = fetch_landing_pages(candidate_urls, out_dir=lp_dir, max_pages=max_landing_pages)
        landing_pages_out = pages
        artifact = lp_dir / "landing_pages.json"
        artifact.write_text(json.dumps({"pages": pages, "stats": lp_stats}, indent=2), encoding="utf-8")
        if lp_stats["urls_failed"] > 0 and lp_stats["urls_succeeded"] == 0:
            status = "failed"
            failure_reason = f"all urls failed: {lp_stats['failures'][:3]}"
        elif lp_stats["urls_failed"] > 0:
            status = "partial"
            failure_reason = f"{lp_stats['urls_failed']}/{lp_stats['urls_attempted']} urls failed"
        else:
            status = "ok"
            failure_reason = None
        sources.append({
            "source": "landing_pages",
            "status": status,
            "item_count": len(pages),
            "content_hash": _content_hash(pages),
            "artifact_uri": "file://" + str(artifact).replace("\\", "/"),
            "failure_reason": failure_reason,
        })

    return {
        "business_id": business_id,
        "cycle_id": cycle_id,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "sources": sources,
        "reddit_threads": reddit_threads,
        "ads_library_snapshot": ads_library_snapshot,
        "landing_pages": landing_pages_out,
        "notes": "L2 cycle-fresh corpus. Session A V1 scrapers (Reddit / Ads Library / landing pages).",
    }
