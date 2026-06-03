# lib/asset_gen — Phase 3 Producer (D-019)

Mechanical asset generation. Takes one CreativeBrief variant + imagery rules + a cost cap, returns one ProducedAsset shaped for `schemas/ProducedAssets.schema.json` and a row of `marketing.produced_assets`.

Per D-019 the Producer is mechanical — no creative judgment, no hook rewrites, only technical formatting flags. The Director phase (the Creative and Copy agent's `creativeBrief`) is the load-bearing creative pass; the Producer's job is to call the right provider, persist bytes, and return a row.

## Module layout

```
lib/asset_gen/
├── __init__.py             # public API: produce_variant, CostAccumulator, ProduceError, CostCapHalt
├── prompt_builder.py       # visualSpec + imagery_rules → Flux positive prompt
├── router.py               # variant.format + backendRouting → (provider, backend)
├── produce.py              # main entry point
├── produce_test.py         # smoke test (offline + live)
└── providers/
    ├── __init__.py
    ├── replicate.py        # Flux 2 Pro + Seedream 4.5 (stdlib urllib, no Replicate SDK)
    ├── fal.py              # STUB — Veo 3.1 Fast (deferred)
    ├── higgsfield.py       # STUB — Cinematic Studio 3.0 / Soul (deferred)
    └── elevenlabs.py       # STUB — Multilingual v2 voiceover (deferred)
```

Stdlib-only. No pip dependencies. No Replicate SDK (matches the house style of `lib/meta_cli`, `lib/analytics`, `lib/compliance_lint`).

## Public API

```python
from lib.asset_gen import produce_variant, CostAccumulator

acc = CostAccumulator(cap_usd=1.00)
asset = produce_variant(
    variant=creative_brief["variantPlan"][0],
    business_id=business_id,
    brief_id=brief_id,
    campaign_brief_id=campaign_brief_id,
    imagery_rules=business_profile["brand_voice"]["imagery_rules"],
    aspect_ratio="1:1",
    cost_accumulator=acc,
    download_dir="artifacts/<runId>/produced",
)
# asset is shaped for schemas/ProducedAssets.schema.json ProducedAsset
# + an `_extras` key with provider metadata (provider, model, prediction_id,
# cost_usd, local_path, replicate_url, replicate_metadata)
```

## Imagery rules → prompt translation

Flux 2 Pro on Replicate does **not** accept a `negative_prompt` field (verified live via `GET /v1/models/black-forest-labs/flux-2-pro` — the input schema lists only `prompt`, `aspect_ratio`, `resolution`, `output_format`, `safety_tolerance`, `seed`, `width`, `height`, `input_images`, `output_quality`).

`prompt_builder.build_flux_prompt(visual_spec, imagery_rules, style_preset='editorial_documentary')` therefore expresses every "avoid" constraint *inside* the positive prompt. The strategy:

1. **Scene** — `visualSpec.imageOrVideoDescription` (what to render).
2. **Aesthetic** — `visualSpec.designNotes` (palette / lighting cues).
3. **Style preset frame** (Session D) — one of 5 fixed clauses selected by the `style_preset` parameter from `_STYLE_PRESET_FRAMES`:
   - `editorial_documentary` — restrained natural-light magazine photography (default; backward-compat with Phase 3 first-slice 4 samplebrand variants)
   - `typographic_poster` — bold typographic poster style, large text overlay rendered crisply on solid/minimally-textured background
   - `pov_native` — iPhone POV / first-person aesthetic, candid feed-native framing
   - `environmental_gritty` — high-contrast real-world setting (workshop / kitchen / street at dawn), unposed
   - `framework_diagram` — clean diagrammatic illustration, whiteboard/sketch/boxed-comparison layout
   Unknown preset → fallback to `editorial_documentary` (no crash). The Director (creative-and-copy.md) is authoritative for `variant.style_preset`; the schema's allOf if/then requires it when `ideationReportId` is non-null on the brief.
4. **Text overlay** (Session D) — when `visualSpec.textOverlay` is non-empty, append `Rendered text reads exactly: "<copy>".` so Flux 2 Pro renders the brand-critical typography natively. Required for `typographic_poster` + `framework_diagram` presets (Director-side check; complianceNotes when violated). For other presets, textOverlay is typically empty.
5. **Rule** — when `imagery_rules.forbidden_in_visuals` is non-empty, append a positive-frame rendering of the rule: "Frame contains only adult men or no people at all. Absolutely no women of any age, no female children, …". Flux follows affirmative constraints more reliably than negations.
6. **Avoid clauses** — `visualSpec.avoid` items joined as a trailing "Avoid: …" clause for the model's secondary attention pass.

For the samplebrand brief (`business_id=6f1fcfe7-…`), the live rules carry:
- `allowed_in_visuals`: men of any age, male-coded environments, objects/environments without people, background male extras.
- `forbidden_in_visuals`: ANY women of any age, ANY girls / female children, the founder himself, actors portraying the founder, identifiable real third-party people, third-party brand logos.

The verified dry-run-20260513-run02 render produced 4 rule-compliant images at 1:1.

## Provider routing

| variant.format | backendRouting key | Provider | Backend identifier |
|---|---|---|---|
| `static_image` | `image` (default `flux2_pro`) | Replicate | `flux2_pro` or `seedream_4_5` |
| `video` | `video` (default `veo_3_1_fast`) | fal.ai (stub) or Higgsfield (stub) | `veo_3_1_fast` / `cinematic_studio_3_0` / `soul` |
| `voiceover` | `voiceover` | ElevenLabs (stub) | `elevenlabs_multilingual_v2` |

Phase 3 first slice ships Replicate static_image only. Video + voiceover stubs raise `NotImplementedError`; they'll wire up in subsequent slices when a variant in the pipeline calls for them.

## Cost accounting (Phase 3.9)

`CostAccumulator` is the per-cycle USD spend tracker. The Producer charges BEFORE each provider call so a `CostCapHalt` raises without spending. History captures every charge.

Default cap is `$5.00` if no accumulator is passed — matches `business_profiles.daily_spend_cap` floor on the first client. Production callers should construct an accumulator sized to the client's actual cap.

Per-unit costs live in `providers/replicate.py::_MODEL_COST_USD` (Flux 2 Pro $0.04, Seedream 4.5 $0.04 as of 2026-05-13). Refresh if Replicate publishes a price change.

## Credentials

`AGENT_REPLICATE_API_TOKEN` is read from `os.environ` (D-033 — persisted in Vercel env on the `coaching-website` project, retrieved via `vercel env pull`). NEVER hardcoded. An explicit `api_token=` overrides for tests.

## Testing

```bash
# Offline tests (no network) — 20/20 should pass (D-058 added 5 reference-image cases).
python -m lib.asset_gen.produce_test offline

# Fidelity-check helper tests — 14/14 should pass.
python -m lib.asset_gen.fidelity_check_test

# Live render against Replicate (costs ~$0.04 per variant).
# Requires AGENT_REPLICATE_API_TOKEN in env.
python -m lib.asset_gen.produce_test render \
    --brief artifacts/20260513-run02/creative_brief.json \
    --out-dir artifacts/20260513-run02/produced \
    --imagery-rules-file artifacts/20260513-run02/imagery_rules.json \
    --aspect-ratio 1:1
```

The live render writes:
- One PNG per variant at the chosen aspect ratio (durable local copy; Replicate URLs expire in ~1h).
- `produced_assets.json` — canonical ProducedAssets payload (schema-valid).
- `_extras.json` — per-asset provider metadata + cost history.

## Persistence

The current orchestrator wiring is: render → schema-validate → INSERT into `marketing.produced_assets`. The `uri` column carries `file://` for now (Phase 3 first slice). When the storage-bucket-upload path lands, `uri` will carry the `marketing_creative_assets` bucket URL and the local `file://` will move to a notes field. The bucket already exists (Phase 1.7 — empty until Producer writes).

## D-058 reference-image fidelity guardrail (landed 2026-05-17)

When a CreativeBrief variant carries `product_sku`, the Producer looks up
`businessProfile.brand_reference_assets[product_sku]` (falling back to
`primary_product`), binds the URL to the provider in image-to-image mode,
and writes `reference_image_url` + `reference_fidelity_check='pending'` on the
produced_asset row. The post-render vision-LLM verdict ('passed' / 'failed')
is written later by the orchestrator's vision-check subagent per the D-040
subagent path; this module provides `apply_verdict(asset_id, verdict, reason,
execute_sql)` as the SQL writer the orchestrator calls. The subagent prompt
contract is documented in `fidelity_check.py::VISION_VERDICT_CONTRACT`.

Variants that have no product to depict (typographic / framework) MAY set
`fidelity_opt_out: true` on the variantPlan entry — the Producer writes
`reference_fidelity_check='not_applicable'` to mark the explicit Director
decision rather than leaving NULL (ambiguous absence).

The Director's hard rule in `.claude/agents/creative-and-copy.md` governs when
`product_sku` and `fidelity_opt_out` should be set. The DB schema and JSON
schema both enforce the coherence rule "if fidelity_check is pending/passed/
failed, reference_image_url must be set."

## What's NOT in this slice

- Multi-aspect-ratio rendering per call (the caller currently picks one ratio at a time).
- Seedream 4.5 path (still wired in the router; not exercised by any current variant).
- NSFW filter (Phase 3.6).
- Brand check (Phase 3.7).
- Text overlay (Phase 3.5).
- fal.ai / Higgsfield / ElevenLabs (stubs).
- Supabase Storage upload (the bucket exists; Producer currently writes local file:// URIs).
- OCR readability check on overlay text (Phase 0.26.3).
- Vision-check subagent dispatch (D-058 second half). The lib helpers exist; the orchestrator step that invokes the subagent and routes the verdict through `apply_verdict` wires up alongside Phase 5b when real-CLI execution is on.
