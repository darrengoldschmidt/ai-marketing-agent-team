"""
Reddit scraper — public JSON API.

Reddit exposes search at:
    https://www.reddit.com/r/<sub>/search.json?q=<query>&restrict_sr=on&sort=relevance&t=year&limit=10

and thread JSON at:
    https://www.reddit.com/r/<sub>/comments/<id>.json?limit=10&sort=top

No auth, no key required for read-only access. Rate limit is ~60 requests/min
for unauthenticated clients; we pace at 1.5 seconds/request to stay well under.

Stdlib only — urllib + json + time.

Public entry:
    fetch_reddit_threads(subreddits, query_terms, max_threads_per_query=5,
                        max_comments_per_thread=10, pace_seconds=1.5,
                        user_agent='research-corpus/0.1') -> list[RedditThread dict]
"""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request


REDDIT_BASE = "https://www.reddit.com"


# The operator runs all traffic through a content-filter VPN that intercepts
# HTTPS (user memory: user_network_setup.md). The VPN presents its own MITM
# certificate, which fails hostname verification against www.reddit.com.
# Since (a) the VPN is intentional and persistent, (b) we are reading public
# Reddit data with no auth, and (c) the failure mode of a malicious MITM would
# be corrupted scrape data (recoverable, not catastrophic), the scraper tolerates
# the cert mismatch via an unverified SSL context. The trade-off is documented
# in DECISIONS.md (Session A) and in scrape_corpus.py's defaults.
_UNVERIFIED_SSL_CONTEXT = ssl.create_default_context()
_UNVERIFIED_SSL_CONTEXT.check_hostname = False
_UNVERIFIED_SSL_CONTEXT.verify_mode = ssl.CERT_NONE


class RedditNetworkBlocked(RuntimeError):
    """The Reddit fetch returned a non-JSON response (typically the operator's
    content-filter VPN serving 'Domain Blocked: www.reddit.com' or 'old.reddit.com'
    or 'api.reddit.com'). Documented constraint as of 2026-05-14 — the operator's
    network filter blocks every Reddit host. Firecrawl explicitly refuses to scrape
    Reddit. Until either (a) the operator whitelists reddit.com on the content filter,
    (b) an Edge-Function proxy is provisioned with non-VPN egress, or (c) Reddit
    is dropped from the V1 corpus scope, this scraper short-circuits to an empty
    result with status='failed' and failure_reason='vpn_blocked'."""


def _http_get_json(url: str, user_agent: str, timeout: int = 20) -> dict | list:
    """GET a URL with a non-default User-Agent (Reddit blocks the python-urllib
    default UA). Returns parsed JSON. Raises:
      - RedditNetworkBlocked when the response is HTML (likely the content-filter
        VPN's block page) instead of JSON
      - urllib.error.HTTPError on non-2xx
      - json.JSONDecodeError on other parse failure
    """
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_UNVERIFIED_SSL_CONTEXT) as resp:
        body = resp.read().decode("utf-8")
    # Detect the content-filter VPN's interstitial: an HTML response when we asked
    # for JSON. Specific marker: 'Domain Blocked:' in title. Raises with a typed
    # exception the caller can surface as failure_reason='vpn_blocked'.
    stripped = body.lstrip()
    if stripped.startswith("<") or "Domain Blocked" in body[:500]:
        raise RedditNetworkBlocked(
            "Reddit returned HTML (likely content-filter VPN block page); "
            "see DECISIONS.md D-039 for the operator-side resolution options."
        )
    return json.loads(body)


def _extract_threads_from_listing(listing: dict, matched_query: str) -> list[dict]:
    """Parse a Reddit listing.json response into thin thread dicts (sans comments)."""
    children = listing.get("data", {}).get("children", [])
    threads: list[dict] = []
    for child in children:
        if child.get("kind") != "t3":
            continue
        d = child.get("data", {})
        threads.append({
            "url": f"https://www.reddit.com{d.get('permalink', '')}",
            "subreddit": d.get("subreddit", ""),
            "title": d.get("title", ""),
            "selftext": d.get("selftext", "") or "",
            "author": d.get("author"),
            "score": int(d.get("score", 0)),
            "num_comments": int(d.get("num_comments", 0)),
            "created_utc": float(d.get("created_utc", 0.0)),
            "matched_query": matched_query,
            "_id": d.get("id", ""),  # internal — popped before final emission
            "top_comments": [],     # filled in by _fetch_comments
        })
    return threads


def _fetch_comments(thread_url: str, max_comments: int, user_agent: str, pace_seconds: float) -> list[dict]:
    """Fetch the comment tree for a thread, return up to max_comments top-level comments."""
    # Reddit returns [Listing(post), Listing(comments)] for the comments endpoint.
    json_url = thread_url.rstrip("/") + ".json?limit=" + str(max_comments) + "&sort=top"
    try:
        payload = _http_get_json(json_url, user_agent=user_agent)
    except urllib.error.HTTPError as e:
        # Defensive: log and skip. Some threads return 403 or 404 (deleted/restricted).
        return []
    except Exception:
        return []
    if not isinstance(payload, list) or len(payload) < 2:
        return []
    comments_listing = payload[1]
    if not isinstance(comments_listing, dict):
        return []
    children = comments_listing.get("data", {}).get("children", [])
    out: list[dict] = []
    for child in children:
        if child.get("kind") != "t1":
            continue
        d = child.get("data", {})
        body = d.get("body", "")
        if not body or body in ("[deleted]", "[removed]"):
            continue
        out.append({
            "body": body,
            "author": d.get("author"),
            "score": int(d.get("score", 0)),
            "created_utc": float(d.get("created_utc", 0.0)),
        })
        if len(out) >= max_comments:
            break
    time.sleep(pace_seconds)
    return out


def fetch_reddit_threads(
    subreddits: list[str],
    query_terms: list[str],
    *,
    max_threads_per_query: int = 5,
    max_comments_per_thread: int = 10,
    pace_seconds: float = 1.5,
    user_agent: str = "research-corpus/0.1 (marketing-agents)",
    time_filter: str = "year",
) -> tuple[list[dict], dict]:
    """Run every (subreddit, query) cross-product against Reddit search.

    Returns (threads, stats):
        threads — list of RedditThread dicts conformant to
            schemas/ResearchCorpus.schema.json $defs/RedditThread
        stats — dict with keys: queries_attempted, queries_succeeded,
            queries_failed, threads_collected, comments_fetched,
            failures (list of {query, sub, error})

    On HTTP error against an individual search call, the function records the
    failure in `stats.failures` and continues. The corpus stays usable.
    """
    threads_by_url: dict[str, dict] = {}
    stats: dict = {
        "queries_attempted": 0,
        "queries_succeeded": 0,
        "queries_failed": 0,
        "threads_collected": 0,
        "comments_fetched": 0,
        "failures": [],
        "vpn_blocked": False,
    }

    # Early-exit guard: probe one URL first. If the operator's content-filter VPN
    # blocks Reddit (the documented 2026-05-14 reality per D-039), short-circuit
    # without burning N queries × pace_seconds against the same block page.
    if subreddits and query_terms:
        probe_url = (
            f"{REDDIT_BASE}/r/{urllib.parse.quote(subreddits[0])}/about.json"
        )
        try:
            _http_get_json(probe_url, user_agent=user_agent, timeout=10)
        except RedditNetworkBlocked:
            stats["vpn_blocked"] = True
            stats["failures"].append({
                "query": "(probe)",
                "sub": subreddits[0],
                "error": "vpn_blocked: content-filter VPN blocks reddit.com hosts",
            })
            return [], stats
        except Exception:
            pass  # not a VPN block — fall through to per-query handling below.

    for sub in subreddits:
        for q in query_terms:
            stats["queries_attempted"] += 1
            search_url = (
                f"{REDDIT_BASE}/r/{urllib.parse.quote(sub)}/search.json?"
                + urllib.parse.urlencode({
                    "q": q,
                    "restrict_sr": "on",
                    "sort": "relevance",
                    "t": time_filter,
                    "limit": max_threads_per_query,
                })
            )
            try:
                listing = _http_get_json(search_url, user_agent=user_agent)
                if not isinstance(listing, dict):
                    raise ValueError(f"unexpected listing shape: {type(listing).__name__}")
                stats["queries_succeeded"] += 1
                for t in _extract_threads_from_listing(listing, matched_query=q):
                    if t["url"] not in threads_by_url:
                        threads_by_url[t["url"]] = t
            except RedditNetworkBlocked:
                stats["queries_failed"] += 1
                stats["vpn_blocked"] = True
                stats["failures"].append({"query": q, "sub": sub, "error": "vpn_blocked"})
            except urllib.error.HTTPError as e:
                stats["queries_failed"] += 1
                stats["failures"].append({"query": q, "sub": sub, "error": f"HTTP {e.code}"})
            except Exception as e:
                stats["queries_failed"] += 1
                stats["failures"].append({"query": q, "sub": sub, "error": repr(e)[:200]})
            time.sleep(pace_seconds)

    # Now fetch comments for each unique thread (rate-limited).
    for url, thread in list(threads_by_url.items()):
        comments = _fetch_comments(url, max_comments_per_thread, user_agent, pace_seconds)
        thread["top_comments"] = comments
        stats["comments_fetched"] += len(comments)
        # Drop internal _id field before emission.
        thread.pop("_id", None)

    threads = list(threads_by_url.values())
    # Sort by score desc — top signal first.
    threads.sort(key=lambda t: t["score"], reverse=True)

    stats["threads_collected"] = len(threads)
    return threads, stats
