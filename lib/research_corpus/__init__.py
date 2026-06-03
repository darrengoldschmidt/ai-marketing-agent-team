"""
lib/research_corpus — L2 cycle-fresh research scraping (D-036).

Three V1 scrapers (D-037):
    - reddit.py        — public JSON API; pure stdlib (urllib).
    - landing_pages.py — firecrawl CLI subprocess; falls back to urllib for simple pages.
    - ads_library.py   — firecrawl CLI subprocess against facebook.com/ads/library/;
                         operator-paste fallback per D-038.

normalizer.py assembles the three outputs into a single ResearchCorpus.json
shape (validated against schemas/ResearchCorpus.schema.json).

Each scraper is independently invocable so a partial failure (e.g., Ads Library
blocked, Reddit + landing pages green) still produces a usable corpus.

Public API (top-level):
    scrape_corpus(business_id, cycle_id, research_seeds, out_dir, cost_cap_usd=2.0)
        -> dict shaped for ResearchCorpus.schema.json

Stdlib-only at the Python layer. firecrawl is shelled out as a subprocess.
"""

from .scrape_corpus import scrape_corpus, ScrapeError

__all__ = ["scrape_corpus", "ScrapeError"]
