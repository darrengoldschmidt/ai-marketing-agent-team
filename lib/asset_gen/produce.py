"""
Main Producer entry point — turns one CreativeBrief variant into one
ProducedAsset (one row of marketing.produced_assets).

Phase 3 first slice scope (2026-05-14):
  - static_image only (Replicate Flux 2 Pro)
  - one aspect ratio per call (caller picks 1:1 / 4:5 / 9:16 — must appear
    in variant.aspectRatios)
  - cost-cap accounting via shared CostAccumulator (Phase 3.9 hard rule —
    halt before any provider call that would exceed the cap)
  - imagery rules pulled from business_profile.brand_voice.imagery_rules and
    baked into the Flux positive prompt by prompt_builder.build_flux_prompt
  - returns a dict shaped for schemas/ProducedAssets.schema.json plus an
    `_extras` payload with provider metadata not in the schema

Stdlib-only. No pip dependencies. No Replicate SDK.

Token resolution: AGENT_REPLICATE_API_TOKEN from os.environ by default; an
explicit `api_token=` overrides for tests. The agent NEVER hardcodes the
value (D-033 + reference_agent_credentials_registry.md).
"""

from __future__ import annotations

import os
import uuid

from .prompt_builder import build_flux_prompt
from .providers import replicate as _replicate
from .router import pick_provider


class ProduceError(RuntimeError):
    pass


class CostCapHalt(ProduceError):
    """Raised when a Producer call would exceed the per-cycle cost cap
    (D-012 hard floor; Phase 3.9 'cost_cap_halt' alert path)."""


class CostAccumulator:
    """Tracks per-cycle USD spend across provider calls.

    The Producer charges BEFORE calling the provider so a cap-exceeded
    condition raises without spending. History captures every charge for
    audit-log emission downstream.
    """

    def __init__(self, cap_usd: float):
        self.cap_usd = float(cap_usd)
        self.spent_usd = 0.0
        self.history: list[dict] = []

    def charge(self, amount_usd: float, *, label: str) -> None:
        projected = self.spent_usd + float(amount_usd)
        if projected > self.cap_usd:
            raise CostCapHalt(
                f"cost cap ${self.cap_usd:.2f} exceeded by {label} "
                f"(spent ${self.spent_usd:.4f}, this call ${amount_usd:.4f})"
            )
        self.spent_usd = projected
        self.history.append({"label": label, "amount_usd": float(amount_usd)})


def produce_variant(
    *,
    variant: dict,
    business_id: str,
    brief_id: str,
    campaign_brief_id: str,
    matrix_test_id: str | None = None,
    imagery_rules: dict | None = None,
    aspect_ratio: str = "1:1",
    api_token: str | None = None,
    cost_accumulator: CostAccumulator | None = None,
    download_dir: str | None = None,
    input_images: list[str] | None = None,
    reference_image_url: str | None = None,
    fidelity_opt_out: bool = False,
) -> dict:
    """Render one ProducedAsset for one variant at one aspect ratio.

    Args:
      variant: dict from CreativeBrief.variantPlan[i] (carries variantId,
        hookId, intentFilterId, format, aspectRatios, backendRouting,
        visualSpec).
      business_id: marketing.business_profiles UUID.
      brief_id: marketing.creative_briefs UUID.
      campaign_brief_id: marketing.campaign_briefs UUID.
      matrix_test_id: optional — when set, the returned matrix_coords MUST
        be non-null (D-021). Phase 3 first-slice variants on the sample-
        brand brief carry no matrix_test, so this stays None.
      imagery_rules: business_profile.brand_voice.imagery_rules dict
        (forbidden_in_visuals list). None → no rule enforcement.
      aspect_ratio: '1:1' / '4:5' / '9:16' — must appear in variant.aspectRatios.
      api_token: Replicate API token. Default reads AGENT_REPLICATE_API_TOKEN
        from os.environ.
      cost_accumulator: shared CostAccumulator. None → fresh accumulator at
        $5.00 cap (matches the floor in business_profiles for the first
        client; production callers should pass an accumulator sized to the
        client's actual daily_spend_cap).
      download_dir: local directory for durable bytes (Replicate URLs expire
        in ~1 hour). None → skip download; storage_url = Replicate URL.
      input_images: low-level provider-side input_images list (passed directly
        to Replicate). Use this for cases where the operator needs full control
        over the input_images array. For the normal reference-image binding,
        pass `reference_image_url` instead — it semantically marks the URL as
        the fidelity-check reference and writes it to produced_assets.
      reference_image_url: D-058 — the marketing_brand_assets bucket URL of
        the operator-supplied reference image to bind in image-to-image mode.
        When set, the URL is appended to input_images (so the provider renders
        img2img against it) AND surfaced on the returned ProducedAsset row as
        `reference_image_url` + `reference_fidelity_check='pending'`. The
        orchestrator's downstream vision-check subagent flips 'pending' to
        'passed' / 'failed'. None → text-to-image render, fidelity_check left
        NULL (or 'not_applicable' when fidelity_opt_out=True).
      fidelity_opt_out: D-058 — Director-level decision that this variant has
        no product/person to depict (e.g., a pure-typographic poster), so
        fidelity checking is conceptually undefined. When True AND no
        reference_image_url is bound, the Producer writes
        `reference_fidelity_check='not_applicable'`. When True with a reference
        bound, the opt-out is ignored (a bound reference always demands a
        verdict).

    Returns:
      dict shaped for schemas/ProducedAssets.schema.json ProducedAsset, plus
      an `_extras` key with provider metadata (provider, model, prediction_id,
      cost_usd, local_path, replicate_metadata). The orchestrator-side wrapper
      drops `_extras` before persisting the canonical payload.

    Raises:
      ProduceError if the variant is malformed.
      CostCapHalt if the cost cap would be exceeded.
      ReplicateError (from providers.replicate) on Replicate-side failure.
    """
    if api_token is None:
        api_token = os.environ.get("AGENT_REPLICATE_API_TOKEN", "")
    if not api_token:
        raise ProduceError("AGENT_REPLICATE_API_TOKEN not set in environment")

    if cost_accumulator is None:
        cost_accumulator = CostAccumulator(cap_usd=5.0)

    fmt = variant.get("format")
    routing = variant.get("backendRouting") or {}
    visual_spec = variant.get("visualSpec") or {}
    allowed_ratios = variant.get("aspectRatios") or []

    if aspect_ratio not in allowed_ratios:
        raise ProduceError(
            f"aspect_ratio {aspect_ratio!r} not in variant.aspectRatios "
            f"{allowed_ratios!r}"
        )

    provider, backend = pick_provider(fmt, routing)
    if provider != "replicate":
        raise ProduceError(
            f"provider {provider!r} (backend {backend!r}) not implemented "
            "in Phase 3 first slice — only Replicate static_image supported"
        )

    # Session D extension: thread the variant's style_preset through to the
    # prompt builder. Default `editorial_documentary` preserves backward-compat
    # with the 4 samplebrand variants rendered in Phase 3 first slice
    # before Session D landed. The Director (creative-and-copy.md) is the
    # authoritative source for `style_preset` per variant; the schema validates
    # the closed enum at handoff time.
    style_preset = (variant.get("style_preset") or "editorial_documentary").strip()

    # D-060: hypermotion is video-only. A variant with style_preset='hypermotion'
    # on a non-video format would silently fall back to editorial_documentary in
    # the prompt_builder (unknown-preset fallback) — that's the same silent-
    # failure class that the operator's YouTube transcript called out for the
    # sleep-supplement disaster. Raise instead.
    if style_preset == "hypermotion" and fmt != "video":
        raise ProduceError(
            f"style_preset='hypermotion' is video-only (D-060) but variant "
            f"{variant.get('variantId', '?')!r} has format={fmt!r}. The Director "
            "must either change the variant's format to 'video' (and route the "
            "backend through Higgsfield's cinematic_studio_3_0 / soul) or pick a "
            "different style_preset."
        )

    prompt = build_flux_prompt(visual_spec, imagery_rules, style_preset=style_preset)

    # D-058: when a reference image is bound, append it to input_images so the
    # provider runs img2img against it. The Producer keeps the user-provided
    # input_images list (if any) and merges the reference URL on top — the
    # reference is the load-bearing one for fidelity checking.
    effective_input_images: list[str] | None = None
    if reference_image_url:
        effective_input_images = list(input_images or []) + [reference_image_url]
    elif input_images:
        effective_input_images = list(input_images)

    unit_cost = _replicate.cost_for_backend(backend)
    cost_accumulator.charge(
        unit_cost,
        label=f"{variant.get('variantId', '?')}/{aspect_ratio}",
    )

    result = _replicate.generate_image(
        backend=backend,
        prompt=prompt,
        aspect_ratio=aspect_ratio,
        api_token=api_token,
        input_images=effective_input_images,
    )

    storage_uri = result["url"]
    local_path: str | None = None
    if download_dir is not None:
        os.makedirs(download_dir, exist_ok=True)
        variant_id = variant["variantId"]
        ratio_token = aspect_ratio.replace(":", "x")
        local_path = os.path.join(download_dir, f"{variant_id}_{ratio_token}.png")
        _replicate.download_url(result["url"], local_path)
        storage_uri = "file://" + local_path.replace("\\", "/")

    asset_id = str(uuid.uuid4())
    seed_value = result.get("seed")
    seed_str = str(seed_value) if seed_value is not None else None

    matrix_coords = None
    if matrix_test_id is not None:
        # D-021: when a matrix_test is in play, matrix_coords MUST be
        # non-null. The samplebrand first-slice brief has
        # matrixTestId=null so this branch does not fire today; the variant
        # would need to carry per-asset axis coords for a matrix-mode call.
        matrix_coords = variant.get("matrixCoords") or {}

    # D-058: surface the reference-image fidelity state on the returned row.
    # - reference bound  → URL + 'pending' (orchestrator's vision-check subagent
    #                      flips to 'passed'/'failed' downstream)
    # - no reference + Director opted out → 'not_applicable' (no URL)
    # - no reference, default                → both NULL
    # The DB CHECK produced_assets_fidelity_check_requires_url mirrors this:
    # 'pending'/'passed'/'failed' all demand a non-null URL.
    if reference_image_url:
        fidelity_check_value: str | None = "pending"
    elif fidelity_opt_out:
        fidelity_check_value = "not_applicable"
    else:
        fidelity_check_value = None

    notes = (
        f"replicate_prediction_id={result['prediction_id']}; "
        f"replicate_url={result['url']}; "
        f"local_path={local_path or ''}; "
        f"cost_usd={unit_cost:.4f}; "
        f"style_preset={style_preset}; "
        f"reference_image_url={reference_image_url or ''}; "
        f"reference_fidelity_check={fidelity_check_value or ''}"
    )

    return {
        "asset_id": asset_id,
        "variant_id": variant["variantId"],
        "hook_id": variant["hookId"],
        "intent_filter_id": variant["intentFilterId"],
        "matrix_coords": matrix_coords,
        "asset_type": "image",
        "backend": backend,
        "prompt": prompt,
        "seed": seed_str,
        "aspect_ratio": aspect_ratio,
        "regeneration_count": 0,
        "storage_url": storage_uri,
        "ocr_text": "",
        "voiceover_script": None,
        "duration_seconds": None,
        "brand_check_passed": None,
        "nsfw_check_passed": None,
        "reference_image_url": reference_image_url,
        "reference_fidelity_check": fidelity_check_value,
        "lifecycle_status": "drafted",
        "generation_cost_usd": float(result.get("cost_usd", unit_cost)),
        "skill_id": variant.get("skill_id"),  # D-052 — None when variant did not cite a skill
        "notes": notes,
        "_extras": {
            "business_id": business_id,
            "brief_id": brief_id,
            "campaign_brief_id": campaign_brief_id,
            "provider": "replicate",
            "model": result["model"],
            "cost_usd": result["cost_usd"],
            "prediction_id": result["prediction_id"],
            "replicate_metadata": result["metadata"],
            "local_path": local_path,
            "replicate_url": result["url"],
        },
    }


def produce_variant_spread(
    *,
    variant: dict,
    business_id: str,
    brief_id: str,
    campaign_brief_id: str,
    matrix_test_id: str | None = None,
    imagery_rules: dict | None = None,
    aspect_ratio: str = "1:1",
    api_token: str | None = None,
    cost_accumulator: CostAccumulator | None = None,
    download_dir: str | None = None,
    input_images: list[str] | None = None,
    reference_image_url: str | None = None,
    fidelity_opt_out: bool = False,
) -> list[dict]:
    """D-059 multi-model spread render.

    When the variant's `backendRouting.spread=True`, the Router returns a
    list of (provider, backend) tuples; this helper iterates them, calling
    `produce_variant` once per backend with the per-call variant temporarily
    rebound to that backend. The returned list has one ProducedAsset per
    backend — all share the same `variant_id` but each carries a distinct
    `backend` so Analytics can compare.

    Caller responsibilities:
      - The CostAccumulator's `cap_usd` should be sized for N renders.
        produce_variant charges per call; spread spends N× per variant.
      - The brief's `variantPlan[i].backendRouting.spread` flag is the
        Director's signal; the orchestrator reads it and chooses between
        produce_variant (single) and produce_variant_spread (multi).
      - Spread mode is meaningful early in a brand's lifecycle. Once a
        winning backend emerges, the operator sets
        business_profiles.preferred_backends[style_preset] = <backend>;
        the Director then drops spread on subsequent variants of that
        style_preset and routes to the preferred backend single-mode.

    Returns:
      list[dict] — one ProducedAsset shape per backend. Empty list never
      returned (spread with zero backends raises in the Router).

    Raises:
      ProduceError if the variant is malformed OR spread=False.
      CostCapHalt if the cost cap would be exceeded mid-loop.
      Any per-call exception from produce_variant propagates up — the
      caller is responsible for partial-success handling (the rendered
      assets up to the failing one are NOT rolled back; they exist in the
      cost_accumulator history).
    """
    routing = variant.get("backendRouting") or {}
    if not routing.get("spread"):
        raise ProduceError(
            "produce_variant_spread requires variant.backendRouting.spread=True; "
            "for single-backend renders use produce_variant directly."
        )

    fmt = variant.get("format")
    try:
        spread_list = pick_provider(fmt, routing, spread=True)
    except Exception as e:
        raise ProduceError(f"router rejected spread: {e}") from e

    if cost_accumulator is None:
        cost_accumulator = CostAccumulator(cap_usd=5.0)

    produced: list[dict] = []
    for provider, backend in spread_list:
        # Rebind the variant's per-call backendRouting to the SINGLE backend
        # for this render. produce_variant's single-mode path is unchanged
        # and renders normally. We don't mutate the caller's variant dict —
        # we shallow-copy with the routing field overridden.
        per_call_routing = dict(routing)
        per_call_routing.pop("spread", None)
        per_call_routing.pop("spread_backends", None)
        if fmt == "static_image":
            per_call_routing["image"] = backend
        elif fmt == "video":
            per_call_routing["video"] = backend
        elif fmt == "voiceover":
            per_call_routing["voiceover"] = backend
        per_call_variant = {**variant, "backendRouting": per_call_routing}

        asset = produce_variant(
            variant=per_call_variant,
            business_id=business_id,
            brief_id=brief_id,
            campaign_brief_id=campaign_brief_id,
            matrix_test_id=matrix_test_id,
            imagery_rules=imagery_rules,
            aspect_ratio=aspect_ratio,
            api_token=api_token,
            cost_accumulator=cost_accumulator,
            download_dir=download_dir,
            input_images=input_images,
            reference_image_url=reference_image_url,
            fidelity_opt_out=fidelity_opt_out,
        )
        # Annotate the asset's notes so the operator can see which spread
        # backend this row came from when reading the ledger.
        asset["notes"] = asset.get("notes", "") + f"; spread_provider={provider}"
        produced.append(asset)

    return produced
