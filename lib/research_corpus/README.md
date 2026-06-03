# lib/research_corpus — L2 cycle-fresh research scraping (D-036)

The substrate that breaks the Director out of training-data defaults. Three scrapers fetch public market signal on every `/run-pipeline` call, assemble a unified `ResearchCorpus.json` shape, and persist to `marketing.research_cycle`. Future agents (Research/Positioning, Ideation, Director, Competitive-Recon) read this corpus instead of reasoning from `business_profile` introspection alone.

This is the **L2 layer** of the three-tier research model. L1 (Foundation) is the slow-moving distillation; L3 is the trigger ledger. See **DECISIONS.md D-036** for the full model.

## Module layout

```
lib/research_corpus/
├── __init__.py
├── reddit.py          # Public JSON API; pure stdlib (urllib + json)
├── ads_library.py     # firecrawl CLI subprocess; markdown parser
├── landing_pages.py   # firecrawl CLI subprocess; structure extractor
├── scrape_corpus.py   # orchestrator — runs all three, assembles corpus
└── README.md          # this file
```

Stdlib at the Python layer. Firecrawl is shelled out as a subprocess (CLI v1.12.2 installed at `C:\Users\Owner\AppData\Roaming\npm\firecrawl.CMD`, authenticated via stored credentials).

## Public API

```python
from lib.research_corpus import scrape_corpus, ScrapeError

corpus = scrape_corpus(
    business_id="6f1fcfe7-6eba-4151-8bb5-56c10f8676ce",
    cycle_id="20260514-run01",
    research_seeds=business_profile["research_seeds"],
    out_dir=Path("artifacts/<biz_id>/<cycle_id>/research"),
    max_ads_queries=8,
    max_landing_pages=15,
)
# corpus conforms to schemas/ResearchCorpus.schema.json
```

`research_seeds` is the JSONB column on `marketing.business_profiles` (added in migration `20260514000100`):

```jsonc
{
  "direct_competitors":            [str, ...],   // for Ads Library by-page-name search
  "adjacent_market_queries":       [str, ...],   // for Ads Library by-keyword search
  "reddit_subreddits":             [str, ...],   // r/<name>, no /r/ prefix
  "reddit_query_terms":            [str, ...],
  "competitor_landing_urls_manual":[str, ...],
  "youtube_adjacent_creators":     [str, ...],   // V3 — not yet used
  "notes":                          str
}
```

## V1 source mix (D-037)

| Source | Tool | Status | Why |
|---|---|---|---|
| Reddit threads | Reddit public JSON API (urllib) | ⚠️ Operator VPN blocks; gracefully degrades (D-039) | Best free VOC source — but operator's content-filter VPN blocks every reddit.com host. Three operator-side resolution paths documented. |
| Competitor landing pages | firecrawl CLI subprocess | ✅ Working | Reveals offer, funnel, proof stack, pricing. Clean markdown extraction. |
| Meta Ads Library | firecrawl CLI subprocess | ✅ Working (151 ads first try) | What competitors are running RIGHT NOW + ad longevity. Highest single signal. |

**Verified live 2026-05-14 against samplebrand's seeds:** 151 Ads Library entries pulled across 8 queries in ~27s; 3 landing pages parsed cleanly; Reddit short-circuits early-exit with `vpn_blocked` status. Total cost: ~25 firecrawl credits (~$0.20-0.50).

## V2 / V3 deferred

- **V2:** Trustpilot reviews via `review-scraper` skill, Substack/newsletter archives via `firecrawl-crawl`.
- **V3 / skip:** YouTube comments (needs `AGENT_GOOGLE_API_KEY` provisioning), Twitter/X (post-API-paywall hostile).

## Imagery / network reality

The operator's machine runs a content-filter VPN (per user memory `user_network_setup.md`). The VPN blocks reddit.com hosts AND returns 403 from operator-IP on Trustpilot/Quora. **Routing through firecrawl bypasses the VPN** because firecrawl egresses from firecrawl.dev's cloud — verified working for facebook.com/ads/library, competitor sites, and other public web targets. The Reddit gap is documented in **DECISIONS.md D-039** with three operator-side resolution paths.

## Windows quirks

The firecrawl CLI is shipped as a `.CMD` shim on Windows. Two non-obvious behaviors:
1. **Path resolution** — `subprocess.run(["firecrawl", ...])` fails with `FileNotFoundError`. Fix: `shutil.which("firecrawl")` resolves to the full `.CMD` path at module load.
2. **`&` in URLs** — `.CMD` re-parses arguments through cmd.exe, which treats `&` as a command separator. Fix: pass the command as a single string with `shell=True` and wrap the URL in double quotes.

Both fixes are in `ads_library.py` and `landing_pages.py` as `_FIRECRAWL_BIN` + `cmd_str = '... "..." ...'` patterns.

## Failure handling

Each scraper produces a `SourceSummary` entry with `status` in `{ok, partial, failed, skipped}` and a `failure_reason` string. The orchestrator (`scrape_corpus.py`) NEVER raises on per-source failure — the corpus is emitted with the working sources only. Downstream agents read `sources[].status` to know what they can trust.

Specific known failure modes:
- `reddit: vpn_blocked` — operator's content-filter VPN. D-039.
- `reddit: rate_limited` — Reddit's 60 req/min cap exceeded. Pace at 1.5s/req should prevent this; if it fires, increase `pace_seconds`.
- `ads_library: firecrawl_timeout` — Library page took >120s to render. Increase `wait_for_ms` or check firecrawl credit status.
- `landing_pages: no_seeds_configured` — `research_seeds.competitor_landing_urls_manual` empty. Seed the business profile.

## Persistence

`scrape_corpus.py` returns the corpus dict but doesn't persist directly. The orchestrator (future Session B/E) writes the unified body to `marketing.research_cycle` via the Supabase MCP, with per-source artifact files preserved on disk at `out_dir`. The DB row carries an operationally-actionable subset (top-N ads + landing pages); the full body lives on disk via the `sources[].artifact_uri` pointers.

## What this slice does NOT do

- **L1 Foundation distillation.** The L2 corpus is raw scraped content. Distilling it into the audience pain themes / anti-patterns / voice conventions that the Director uses is `/research-foundation` (future session — sits between L2 scrape and Director).
- **Competitive recon vision-LLM pass.** Categorizing the 151 ads by visual style / offer / longevity via a Sonnet-vision call is `lib/competitive_recon/` (Session B).
- **Ideation / angle scoring.** Turning the corpus into 30 angle candidates and narrowing to 5 is `lib/ideation/` (Session C).
- **Reddit OAuth integration.** Building a Reddit app + persisting `AGENT_REDDIT_CLIENT_ID` + `AGENT_REDDIT_CLIENT_SECRET` for authenticated higher-rate access. Defer until the V1 graceful-degrade path is unsatisfactory.
- **Per-ad detail scrapes.** The ad's external CTA URL (the actual landing URL the click goes to) is JS-rendered behind the "Learn More" button. V1 captures only the advertiser's facebook.com page URL. V2 enhancement would per-ad-detail scrape to harvest external URLs.
- **Image download + vision categorization at scrape time.** V1 captures the `screenshot_uri` field (CDN URL). The competitive-recon agent (Session B) is responsible for fetching the bytes and running the vision LLM.

## Cost

| Operation | Cost |
|---|---|
| One full corpus scrape (8 ads queries + 15 landing pages) | ~25 firecrawl credits (~$0.20-0.50) + 0 cents from Reddit (free API) |
| Per-cycle (daily / weekly cadence) | trivial vs ad spend |
| Monthly burn at 1 cycle/day | ~750 credits (under the 1000-credit allowance) |

Firecrawl credit status: `firecrawl --status` reports current balance. Operator gets a billing alert at 80% utilization.

## Testing

Smoke tests will land in Session B; currently the canonical live-test is the cmd line:

```bash
cd /c/Users/Owner/OneDrive/GitHub/Agents
PYTHONIOENCODING=utf-8 python -c "
from lib.research_corpus import scrape_corpus
from pathlib import Path
import json, time
CYCLE = f'test-{int(time.time())}'
OUT = Path('artifacts/test')/ CYCLE
c = scrape_corpus(
    business_id='<biz uuid>',
    cycle_id=CYCLE,
    research_seeds={
        'direct_competitors': ['<competitor>'],
        'adjacent_market_queries': ['<query>'],
        'reddit_subreddits': ['getdisciplined'],
        'reddit_query_terms': ['overthinking'],
        'competitor_landing_urls_manual': ['https://example.com'],
    },
    out_dir=OUT,
    max_ads_queries=2,
    max_landing_pages=3,
)
print(json.dumps({s['source']: s['status'] for s in c['sources']}, indent=2))
"
```
