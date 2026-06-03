"""
Landing-pages scraper — shells out to firecrawl CLI.

Two sources of URLs:
  1. URLs harvested from ads_library entries' `landing_url` field
     (Director should see what competitors are linking ad clicks to).
  2. business_profile.research_seeds.competitor_landing_urls_manual
     (operator-curated supplemental list).

Output: cleaned page structure — hero headline, subhead, CTA text, section
headlines, proof signals, pricing-presence flag, body excerpt. The Director
references these in visualSpec.designNotes; Research/Positioning references
them in hook engineering.

Stdlib only (subprocess + re + time).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path


_FIRECRAWL_BIN = shutil.which("firecrawl") or shutil.which("firecrawl.cmd") or "firecrawl"


class LandingPageScrapeError(RuntimeError):
    pass


def _firecrawl_scrape_markdown(
    url: str,
    out_path: Path,
    *,
    wait_for_ms: int = 2000,
    timeout_seconds: int = 90,
) -> None:
    # Windows quirk: .CMD shim mishandles bare-list args containing '&'. Use
    # shell=True with manually quoted args so the URL is passed verbatim.
    quoted_url = '"' + url + '"'
    cmd_str = (
        f'"{_FIRECRAWL_BIN}" scrape {quoted_url} '
        f'--format markdown --only-main-content '
        f'--wait-for {int(wait_for_ms)} '
        f'-o "{out_path}"'
    )
    proc = subprocess.run(
        cmd_str,
        shell=True,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
    )
    if proc.returncode != 0:
        raise LandingPageScrapeError(
            f"firecrawl exit {proc.returncode}: {proc.stderr[:400]!r}"
        )
    if not out_path.exists() or out_path.stat().st_size < 100:
        raise LandingPageScrapeError(
            f"firecrawl wrote no usable content to {out_path}"
        )


# Common patterns that signal trust/proof on a landing page. Detected by case-insensitive substring.
_PROOF_MARKERS = [
    ("press_logos", ["as seen in", "featured in", "as featured on"]),
    ("testimonial", ['"', "—", "client says", "client said", "review:", "what our"]),
    ("credentials", ["certified", "phd", "psy.d", "ctaa", "doctorate", "licensed", "accredited"]),
    ("results", ["clients have", "students have", "results", "before and after", "case study"]),
    ("guarantee", ["money-back guarantee", "money back guarantee", "satisfaction guaranteed"]),
    ("follower_count", ["million followers", "subscribers", "listeners", "downloads"]),
]


def _extract_hero(md: str) -> tuple[str | None, str | None]:
    """Return (hero_headline, hero_subheadline) — the first H1 and the following
    paragraph or H2, whichever comes first."""
    # Strip optional markdown front-matter / TOC noise
    lines = md.splitlines()
    headline: str | None = None
    subhead: str | None = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if headline is None and (stripped.startswith("# ") or stripped.startswith("## ")):
            # Skip a generic site title like "# Brand Name" if it's a short single-word — heuristic
            text = stripped.lstrip("# ").strip()
            if len(text) >= 3:
                headline = text
                continue
        elif headline is not None and not subhead:
            if stripped and not stripped.startswith("[") and not stripped.startswith("!["):
                # Trim trailing markdown link syntax
                text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", stripped)
                if len(text) >= 10:
                    subhead = text[:300]
                    break
    return headline, subhead


def _extract_section_headlines(md: str, max_headings: int = 12) -> list[str]:
    out: list[str] = []
    for line in md.splitlines():
        s = line.strip()
        if s.startswith("## ") or s.startswith("### "):
            heading = s.lstrip("# ").strip()
            heading = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", heading)
            if 3 <= len(heading) <= 200:
                out.append(heading)
        if len(out) >= max_headings:
            break
    return out


def _extract_primary_cta(md: str) -> tuple[str | None, str | None]:
    """Find the most likely primary CTA. Heuristic: the first uppercase-or-imperative
    short link text in the body. Looks for: 'Book a call', 'Start now', 'Get started',
    'Apply', 'Sign up', etc."""
    cta_phrases = [
        "book a call", "schedule a call", "schedule your call",
        "apply now", "apply today", "start your application",
        "get started", "start now", "join now", "sign up",
        "book your session", "book a free", "book your free",
        "claim your", "get your free", "download the",
        "learn more", "find out more",
    ]
    for line in md.splitlines():
        ml = re.search(r"\[([^\]]+)\]\(([^)]+)\)", line)
        if ml:
            link_text = ml.group(1).strip().lower()
            for phrase in cta_phrases:
                if phrase in link_text:
                    return ml.group(1).strip(), ml.group(2)
    return None, None


def _extract_proof_elements(md: str) -> list[str]:
    md_lower = md.lower()
    detected: list[str] = []
    for pattern_name, markers in _PROOF_MARKERS:
        for marker in markers:
            if marker in md_lower:
                detected.append(pattern_name)
                break
    return detected


def _pricing_present(md: str) -> bool:
    """Heuristic: does the page show pricing? Detect '$NN' or 'per month' or
    'monthly fee' or 'starting at $'."""
    return bool(re.search(r"\$\s?\d{2,5}|per month|monthly fee|starting at\s*\$|/month|/mo\b", md, re.IGNORECASE))


def fetch_landing_pages(
    urls: list[str],
    *,
    out_dir: Path | str,
    wait_for_ms: int = 2000,
    pace_seconds: float = 0.5,
    max_pages: int = 25,
) -> tuple[list[dict], dict]:
    """Scrape each URL, parse into a LandingPage dict.

    Args:
      urls: list of URLs to scrape. Deduplicated case-insensitively in-place.
      out_dir: where to write per-URL markdown captures.
      max_pages: cap on total scrapes (cost containment).

    Returns (pages, stats):
      pages — list of LandingPage dicts conformant to schemas/ResearchCorpus.schema.json
      stats — urls_attempted / urls_succeeded / urls_failed / failures
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    seen: set[str] = set()
    deduped: list[str] = []
    for u in urls:
        if not u:
            continue
        norm = u.rstrip("/").lower()
        if norm not in seen:
            seen.add(norm)
            deduped.append(u)
        if len(deduped) >= max_pages:
            break

    pages: list[dict] = []
    stats: dict = {
        "urls_attempted": 0,
        "urls_succeeded": 0,
        "urls_failed": 0,
        "failures": [],
    }
    from datetime import datetime, timezone

    for u in deduped:
        stats["urls_attempted"] += 1
        # Slug the URL for the filename
        host = urllib.parse.urlparse(u).netloc.replace(".", "_") or "unknown"
        path_slug = re.sub(r"[^A-Za-z0-9]+", "_", urllib.parse.urlparse(u).path or "/")
        path_slug = path_slug.strip("_")[:50] or "root"
        md_path = out_dir / f"lp__{host}__{path_slug}.md"
        try:
            _firecrawl_scrape_markdown(u, md_path, wait_for_ms=wait_for_ms)
            md = md_path.read_text(encoding="utf-8", errors="replace")
            stats["urls_succeeded"] += 1

            headline, subhead = _extract_hero(md)
            section_headlines = _extract_section_headlines(md)
            cta_text, cta_url = _extract_primary_cta(md)
            proof_elements = _extract_proof_elements(md)
            pages.append({
                "url": u,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "page_title": None,
                "hero_headline": headline,
                "hero_subheadline": subhead,
                "primary_cta_text": cta_text,
                "primary_cta_url": cta_url,
                "section_headlines": section_headlines,
                "proof_elements": proof_elements,
                "pricing_present": _pricing_present(md),
                "body_text_excerpt": md[:2000],
                "source_ad_archive_id": None,
            })
        except subprocess.TimeoutExpired:
            stats["urls_failed"] += 1
            stats["failures"].append({"url": u, "error": "firecrawl_timeout"})
        except LandingPageScrapeError as e:
            stats["urls_failed"] += 1
            stats["failures"].append({"url": u, "error": str(e)[:300]})
        except Exception as e:
            stats["urls_failed"] += 1
            stats["failures"].append({"url": u, "error": repr(e)[:300]})
        time.sleep(pace_seconds)

    return pages, stats
