"""
Meta Ads Library scraper — shells out to the local firecrawl CLI.

firecrawl's cloud egress bypasses the operator's content-filter VPN (which
blocks reddit.com hosts at the DNS layer; the Ads Library at facebook.com/ads/library/
is NOT blocked, but routing through firecrawl is simpler than separate paths).
Verified 2026-05-14: firecrawl returned 29 ads for "mental performance coach" first try.

Stdlib only (subprocess + re + json + time). The firecrawl CLI is installed
at /c/Users/Owner/AppData/Roaming/npm/firecrawl, authenticated via stored
credentials (1,628 credits at session start).

Markdown structure that firecrawl returns for each ad is approximately:
    Library ID: <numeric>
    Started running on <Month DD, YYYY>
    Platforms
    [vendor markers, may say "This ad has multiple versions"]
    See ad details
    * * *
    ![Page Name](<page logo URL>)
    [Page Name](<page facebook URL>)
    **Sponsored**
    <primary text body, may span multiple paragraphs>
    [optional inline link or image markdown]
    ![ad creative](<image URL>)

The parser splits the full document on `Library ID:` boundaries and extracts
per-ad fields by regex. Robust to partial blocks: any ad missing a marker is
emitted with that field=None instead of failing the whole batch.

Public entry:
    fetch_ads_library(queries, country='US', max_ads_per_query=30, ...)
        -> tuple[list[AdsLibraryEntry], stats]
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path


_ADS_LIBRARY_BASE = "https://www.facebook.com/ads/library/"


# Windows subprocess can't resolve bare command names through %PATH% unless
# shell=True is set. Resolve once at module load. Falls back to "firecrawl"
# (POSIX) when shutil.which can't find a .cmd shim.
_FIRECRAWL_BIN = shutil.which("firecrawl") or shutil.which("firecrawl.cmd") or "firecrawl"


class AdsLibraryScrapeError(RuntimeError):
    pass


_LIBRARY_ID_SPLIT = re.compile(r"^Library ID:\s*(\d+)\s*$", re.MULTILINE)


def _build_search_url(query: str, country: str = "US") -> str:
    params = {
        "active_status": "active",
        "ad_type": "all",
        "country": country,
        "q": query,
        "search_type": "keyword_unordered",
    }
    return _ADS_LIBRARY_BASE + "?" + urllib.parse.urlencode(params)


def _firecrawl_scrape_markdown(
    url: str,
    out_path: Path,
    *,
    wait_for_ms: int = 5000,
    timeout_seconds: int = 120,
) -> dict:
    """Run firecrawl scrape against `url` with --wait-for to allow JS rendering;
    write markdown to `out_path`. Returns a small status dict.

    Windows quirk: firecrawl is shipped as a .CMD shim that re-parses arguments
    through cmd.exe. `&` inside a URL is interpreted as a command separator
    unless the URL is wrapped in double quotes AND shell=True is used so the
    string is passed verbatim. Linux/macOS paths don't hit this.

    Raises AdsLibraryScrapeError on subprocess failure (exit != 0).
    """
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
        raise AdsLibraryScrapeError(
            f"firecrawl exit {proc.returncode}: {proc.stderr[:500]!r} "
            f"stdout={proc.stdout[:200]!r}"
        )
    if not out_path.exists() or out_path.stat().st_size < 100:
        raise AdsLibraryScrapeError(
            f"firecrawl wrote no usable content to {out_path} "
            f"(size={out_path.stat().st_size if out_path.exists() else 0})"
        )
    return {
        "scrape_id": _grep_scrape_id(proc.stdout + proc.stderr),
        "bytes": out_path.stat().st_size,
    }


def _grep_scrape_id(text: str) -> str | None:
    m = re.search(r"Scrape ID:\s*([0-9a-f-]+)", text)
    return m.group(1) if m else None


def _parse_ads_from_markdown(md: str, matched_query: str) -> list[dict]:
    """Split the firecrawl markdown into per-ad blocks and parse each block.

    Strategy:
      1. Find every 'Library ID: <num>' anchor — these are the per-ad boundaries.
      2. For each anchor, the block extends until the next anchor (or EOF).
      3. Parse fields with field-specific regexes; missing fields => None.
    """
    matches = list(_LIBRARY_ID_SPLIT.finditer(md))
    ads: list[dict] = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md)
        block = md[start:end]
        ad = _parse_one_ad_block(block, matched_query=matched_query)
        if ad is not None:
            ads.append(ad)
    return ads


def _parse_one_ad_block(block: str, *, matched_query: str) -> dict | None:
    lib_id_match = re.search(r"Library ID:\s*(\d+)", block)
    if not lib_id_match:
        return None
    ad_archive_id = lib_id_match.group(1)

    first_seen_match = re.search(r"Started running on\s+([A-Za-z]+ \d+,\s*\d{4})", block)
    first_seen = first_seen_match.group(1) if first_seen_match else None

    # Page name + URL: the first markdown link AFTER the logo image marker.
    # Pattern: ![Page Name](logo URL)\n\n[Page Name](page URL)
    page_link_match = re.search(
        r"!\[([^\]]+)\]\([^)]+\)\s*\n+\s*\[\1\]\(([^)]+)\)",
        block,
    )
    if page_link_match:
        page_name = page_link_match.group(1)
        page_url = page_link_match.group(2)
    else:
        # Fallback: just any markdown link near "Sponsored"
        sponsored_idx = block.find("**Sponsored**")
        page_name = None
        page_url = None
        if sponsored_idx > 0:
            pre = block[:sponsored_idx]
            link_match = re.search(r"\[([^\]]+)\]\((https?://[^)]+)\)", pre)
            if link_match:
                page_name = link_match.group(1)
                page_url = link_match.group(2)

    # Primary text: paragraph(s) after **Sponsored** and before the next image
    # markdown or the end of the block. We strip out trailing CTA / button text.
    primary_text = None
    sponsored_idx = block.find("**Sponsored**")
    if sponsored_idx >= 0:
        rest = block[sponsored_idx + len("**Sponsored**"):]
        # Stop at the next image markdown or '* * *' separator (next ad's logo).
        end_markers = [
            rest.find("\n!["),
            rest.find("\n* * *"),
            rest.find("\nLearn More"),
            rest.find("\nSign Up"),
            rest.find("\nGet Offer"),
            rest.find("\nShop Now"),
            rest.find("\nDownload"),
        ]
        end_markers = [m for m in end_markers if m > 0]
        cut = min(end_markers) if end_markers else len(rest)
        primary_text = rest[:cut].strip()
        # Truncate at 4000 chars for storage sanity.
        if len(primary_text) > 4000:
            primary_text = primary_text[:4000] + "…"

    # Ad creative image URL. The markdown block typically contains:
    #   1. The page-logo avatar (60×60, appears first — under the page-name image
    #      markdown). This is NOT the ad creative; it's the advertiser's profile pic.
    #   2. The actual ad creative (600×600 preview, embedded inside primary_text as
    #      escaped markdown). This IS what the vision pass needs to read.
    # Strategy: collect ALL Meta CDN image URLs in the block, prefer one whose
    # size hint is `s600x600` or larger; only fall back to `s60x60` if no
    # large-preview is present (rare — most ads have one).
    all_cdn_imgs = re.findall(
        r"\(?(https?://[^)\s\"]+(?:fbcdn|cdninstagram)[^)\s\"]*)\)?",
        block,
    )
    large_imgs = [u for u in all_cdn_imgs if "s600x600" in u]
    medium_imgs = [u for u in all_cdn_imgs if "s320x320" in u]
    small_imgs = [u for u in all_cdn_imgs if "s60x60" in u]
    other_imgs = [u for u in all_cdn_imgs if u not in large_imgs + medium_imgs + small_imgs]
    screenshot_uri = (
        (large_imgs[0] if large_imgs else None)
        or (medium_imgs[0] if medium_imgs else None)
        or (other_imgs[0] if other_imgs else None)
        or (small_imgs[0] if small_imgs else None)
    )

    # Multi-version (carousel) detection.
    is_carousel = "multiple versions" in block.lower()
    format_value: str | None
    if is_carousel:
        format_value = "carousel"
    elif screenshot_uri:
        format_value = "image"
    else:
        format_value = "unknown"

    return {
        "page_name": page_name or "(unknown)",
        "page_id": None,
        "ad_archive_id": ad_archive_id,
        "first_seen": first_seen,
        "last_seen": None,
        "days_active": None,
        "primary_text": primary_text,
        "headline": None,
        "description": None,
        "cta": None,
        # V1: landing_url is the advertiser's facebook page URL captured at
        # search-results parse time. The ad's actual external CTA URL is JS-
        # rendered behind the "Learn More" button and requires per-ad detail
        # scraping to extract (V2 enhancement). Keeping this as the FB page URL
        # is honest about what the parser actually surfaces.
        "landing_url": page_url,
        "format": format_value,
        "screenshot_uri": screenshot_uri,
        # Populated by download_ad_screenshots(...) AFTER fetch_ads_library
        # returns. Null at parse time; competitive-recon's vision pass requires
        # local bytes (CDN URLs expire in ~1h).
        "screenshot_local_path": None,
        "matched_query": matched_query,
        "raw_html_excerpt": block[:1500],
    }


def fetch_ads_library(
    queries: list[str],
    *,
    country: str = "US",
    out_dir: Path | str,
    wait_for_ms: int = 5000,
    pace_seconds: float = 1.0,
) -> tuple[list[dict], dict]:
    """Run firecrawl against each query in `queries`; parse + return all ads.

    Args:
      queries: list of search strings (competitor names AND adjacent-market keywords).
      country: ISO country code for the Ads Library search ('US' for now).
      out_dir: where to write raw per-query markdown captures (audit trail).
      wait_for_ms: ms to wait after page load before scraping (let lazy-loaded ads in).
      pace_seconds: sleep between firecrawl invocations.

    Returns (ads, stats):
      ads — list of AdsLibraryEntry dicts conformant to schemas/ResearchCorpus.schema.json
      stats — queries_attempted / queries_succeeded / queries_failed / ads_collected /
              failures (list of {query, error})
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    ads_by_id: dict[str, dict] = {}
    stats: dict = {
        "queries_attempted": 0,
        "queries_succeeded": 0,
        "queries_failed": 0,
        "ads_collected": 0,
        "failures": [],
    }

    for q in queries:
        stats["queries_attempted"] += 1
        safe_q = re.sub(r"[^A-Za-z0-9]+", "_", q.lower()).strip("_")[:50]
        md_path = out_dir / f"ads_library__{safe_q}.md"
        url = _build_search_url(q, country=country)
        try:
            _firecrawl_scrape_markdown(url, md_path, wait_for_ms=wait_for_ms)
            md = md_path.read_text(encoding="utf-8", errors="replace")
            parsed = _parse_ads_from_markdown(md, matched_query=q)
            stats["queries_succeeded"] += 1
            for ad in parsed:
                key = ad["ad_archive_id"] or f"_no_id_{len(ads_by_id)}"
                if key not in ads_by_id:
                    ads_by_id[key] = ad
        except subprocess.TimeoutExpired:
            stats["queries_failed"] += 1
            stats["failures"].append({"query": q, "error": "firecrawl_timeout"})
        except AdsLibraryScrapeError as e:
            stats["queries_failed"] += 1
            stats["failures"].append({"query": q, "error": str(e)[:300]})
        except Exception as e:
            stats["queries_failed"] += 1
            stats["failures"].append({"query": q, "error": repr(e)[:300]})
        time.sleep(pace_seconds)

    ads = list(ads_by_id.values())
    stats["ads_collected"] = len(ads)
    return ads, stats


def download_ad_screenshots(
    ads: list[dict],
    *,
    out_dir: Path | str,
    timeout_seconds: int = 30,
    pace_seconds: float = 0.1,
    max_bytes: int = 5 * 1024 * 1024,
) -> dict:
    """Fetch screenshot bytes from each ad's screenshot_uri to local disk.

    Mutates each ad dict in place: sets ad['screenshot_local_path'] to the
    file:// URI of the saved bytes on success; leaves it None on failure.

    Why this exists: Meta CDN URLs (fbcdn.net) embed a short-lived signed
    token in the &oe= query parameter. They expire ~1h after the scrape.
    The competitive-recon vision pass (Session B) needs the bytes locally
    so the agent's Read tool can view the image even if hours/days later.

    Stdlib-only. Skips entries missing screenshot_uri or ad_archive_id.
    Skips already-downloaded entries (idempotent re-call).

    Returns stats dict:
      attempted, succeeded, failed, skipped_no_uri, skipped_existing,
      total_bytes, failures (list of {ad_archive_id, error})
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stats: dict = {
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped_no_uri": 0,
        "skipped_existing": 0,
        "total_bytes": 0,
        "failures": [],
    }

    for ad in ads:
        uri = ad.get("screenshot_uri")
        ad_id = ad.get("ad_archive_id")
        if not uri or not ad_id:
            stats["skipped_no_uri"] += 1
            continue

        ext = ".jpg"
        try:
            path = urllib.parse.urlparse(uri).path
            if path.lower().endswith(".png"):
                ext = ".png"
            elif path.lower().endswith(".webp"):
                ext = ".webp"
        except Exception:
            pass

        local = out_dir / f"{ad_id}{ext}"
        if local.exists() and local.stat().st_size > 0:
            ad["screenshot_local_path"] = f"file://{local.as_posix()}"
            stats["skipped_existing"] += 1
            continue

        stats["attempted"] += 1
        try:
            req = urllib.request.Request(
                uri,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/126.0.0.0 Safari/537.36"
                    ),
                    "Accept": "image/*,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                data = resp.read(max_bytes + 1)
            if len(data) == 0:
                raise RuntimeError("empty response body")
            if len(data) > max_bytes:
                raise RuntimeError(f"response exceeded max_bytes={max_bytes}")
            local.write_bytes(data)
            ad["screenshot_local_path"] = f"file://{local.as_posix()}"
            stats["succeeded"] += 1
            stats["total_bytes"] += len(data)
        except Exception as e:
            stats["failed"] += 1
            stats["failures"].append(
                {"ad_archive_id": ad_id, "error": repr(e)[:300]}
            )
        time.sleep(pace_seconds)

    return stats
