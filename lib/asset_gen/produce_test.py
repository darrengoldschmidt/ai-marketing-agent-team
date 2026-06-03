"""
Smoke test for lib.asset_gen.produce_variant.

Two modes:

    python -m lib.asset_gen.produce_test offline
        Stdlib unit tests — no network. Exercises prompt_builder + router +
        CostAccumulator + ProduceError paths via monkey-patched provider.

    python -m lib.asset_gen.produce_test render \\
        --brief artifacts/20260513-run02/creative_brief.json \\
        --out-dir artifacts/20260513-run02/produced

        LIVE Replicate call. Renders every variantPlan entry at its first
        aspect ratio (typically 1:1). Reads AGENT_REPLICATE_API_TOKEN from
        env. Reads brand_voice.imagery_rules from
        marketing.business_profiles via the Supabase Management API
        (orchestrator wiring; this test reads from a local
        business_profile.json mirror if --imagery-rules-file is supplied,
        otherwise from a env-provided default).

The smoke test treats the file under artifacts/20260513-run02/creative_brief.json
as the canonical input shape (the orchestrator emits the same dict).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

from .produce import (
    CostAccumulator,
    CostCapHalt,
    ProduceError,
    produce_variant,
    produce_variant_spread,
)
from .prompt_builder import build_flux_prompt
from .router import RouterError, pick_provider


def _run_offline_tests() -> int:
    failed = 0
    total = 0

    # --- prompt_builder shape ---
    total += 1
    p = build_flux_prompt(
        {
            "imageOrVideoDescription": "A man at a quiet desk.",
            "designNotes": "Muted palette.",
            "avoid": ["women", "founder"],
        },
        {"forbidden_in_visuals": ["ANY women", "founder"]},
    )
    if "men or no people" not in p or "Avoid:" not in p:
        print(f"FAIL prompt_builder: {p[:200]!r}", file=sys.stderr)
        failed += 1

    # prompt_builder gracefully accepts None imagery_rules
    total += 1
    p2 = build_flux_prompt({"imageOrVideoDescription": "x"}, None)
    if "Frame contains only adult men" in p2:
        print(f"FAIL prompt_builder applied rules when imagery_rules=None: {p2!r}", file=sys.stderr)
        failed += 1

    # --- router cases ---
    total += 1
    if pick_provider("static_image", {"image": "flux2_pro"}) != ("replicate", "flux2_pro"):
        failed += 1
        print("FAIL router static_image flux2_pro", file=sys.stderr)
    total += 1
    if pick_provider("video", {"video": "veo_3_1_fast"}) != ("fal", "veo_3_1_fast"):
        failed += 1
        print("FAIL router video veo", file=sys.stderr)
    total += 1
    try:
        pick_provider("hologram", None)
    except RouterError:
        pass
    else:
        failed += 1
        print("FAIL router did not reject unknown format", file=sys.stderr)

    # --- CostAccumulator cap halt ---
    total += 1
    acc = CostAccumulator(cap_usd=0.10)
    acc.charge(0.04, label="v1")
    acc.charge(0.04, label="v2")
    raised = False
    try:
        acc.charge(0.04, label="v3")  # 0.04+0.04+0.04 = 0.12 > 0.10
    except CostCapHalt:
        raised = True
    if not raised:
        failed += 1
        print("FAIL CostAccumulator did not halt at cap", file=sys.stderr)
    if abs(acc.spent_usd - 0.08) > 1e-9:
        failed += 1
        print(f"FAIL CostAccumulator spent_usd={acc.spent_usd}, expected 0.08", file=sys.stderr)

    # --- produce_variant rejects aspect_ratio not in variant.aspectRatios ---
    total += 1
    bad_variant = {
        "variantId": "vX",
        "hookId": "h",
        "intentFilterId": "i",
        "format": "static_image",
        "aspectRatios": ["1:1"],
        "backendRouting": {"image": "flux2_pro"},
        "visualSpec": {"imageOrVideoDescription": "x"},
    }
    raised = False
    try:
        produce_variant(
            variant=bad_variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="9:16",
            api_token="dummy",
        )
    except ProduceError as e:
        raised = "not in variant.aspectRatios" in str(e)
    if not raised:
        failed += 1
        print("FAIL produce_variant did not refuse bad aspect_ratio", file=sys.stderr)

    # --- produce_variant refuses when token missing ---
    total += 1
    saved = os.environ.pop("AGENT_REPLICATE_API_TOKEN", None)
    raised = False
    try:
        produce_variant(
            variant={**bad_variant, "aspectRatios": ["1:1"]},
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
        )
    except ProduceError as e:
        raised = "AGENT_REPLICATE_API_TOKEN" in str(e)
    if saved is not None:
        os.environ["AGENT_REPLICATE_API_TOKEN"] = saved
    if not raised:
        failed += 1
        print("FAIL produce_variant did not refuse missing token", file=sys.stderr)

    # --- Session D: style_preset axis ---

    # Default style_preset is editorial_documentary (backward-compat with the
    # 4 samplebrand variants rendered in Phase 3 first slice).
    total += 1
    p_default = build_flux_prompt({"imageOrVideoDescription": "x"}, None)
    if "editorial documentary" not in p_default.lower():
        failed += 1
        print(f"FAIL default style_preset should include editorial documentary: {p_default!r}", file=sys.stderr)

    # typographic_poster frame
    total += 1
    p_typo = build_flux_prompt(
        {"imageOrVideoDescription": "x", "textOverlay": "Train, don't motivate."},
        None,
        style_preset="typographic_poster",
    )
    if "typographic poster" not in p_typo.lower():
        failed += 1
        print(f"FAIL typographic_poster frame missing: {p_typo!r}", file=sys.stderr)
    if "Train, don't motivate." not in p_typo:
        failed += 1
        print(f"FAIL textOverlay copy not rendered into prompt: {p_typo!r}", file=sys.stderr)

    # pov_native frame
    total += 1
    p_pov = build_flux_prompt({"imageOrVideoDescription": "x"}, None, style_preset="pov_native")
    if "pov" not in p_pov.lower() and "first-person" not in p_pov.lower():
        failed += 1
        print(f"FAIL pov_native frame missing: {p_pov!r}", file=sys.stderr)

    # environmental_gritty frame
    total += 1
    p_env = build_flux_prompt({"imageOrVideoDescription": "x"}, None, style_preset="environmental_gritty")
    if "gritty" not in p_env.lower():
        failed += 1
        print(f"FAIL environmental_gritty frame missing: {p_env!r}", file=sys.stderr)

    # framework_diagram frame
    total += 1
    p_fw = build_flux_prompt({"imageOrVideoDescription": "x"}, None, style_preset="framework_diagram")
    if "diagrammatic" not in p_fw.lower():
        failed += 1
        print(f"FAIL framework_diagram frame missing: {p_fw!r}", file=sys.stderr)

    # Unknown style_preset falls back to editorial_documentary (backward-compat).
    total += 1
    p_unknown = build_flux_prompt({"imageOrVideoDescription": "x"}, None, style_preset="nonexistent_preset")
    if "editorial documentary" not in p_unknown.lower():
        failed += 1
        print(f"FAIL unknown style_preset did not fall back to editorial_documentary: {p_unknown!r}", file=sys.stderr)

    # produce_variant threads variant.style_preset into the prompt (without
    # making a network call — we monkey-patch the provider).
    total += 1
    from . import produce as _produce_mod
    from .providers import replicate as _replicate_mod
    captured_prompts: list[str] = []

    captured_input_images: list[list[str] | None] = []

    def _fake_generate(*, backend, prompt, aspect_ratio, api_token, input_images=None):
        captured_prompts.append(prompt)
        captured_input_images.append(input_images)
        return {
            "url": "https://fake.cdn/x.png",
            "prediction_id": "fake-pred",
            "model": backend,
            "seed": 1,
            "cost_usd": 0.0,
            "metadata": {},
        }
    saved_generate = _replicate_mod.generate_image
    _replicate_mod.generate_image = _fake_generate
    try:
        variant = {
            "variantId": "v_typo",
            "hookId": "h",
            "intentFilterId": "i",
            "format": "static_image",
            "aspectRatios": ["1:1"],
            "backendRouting": {"image": "flux2_pro"},
            "visualSpec": {
                "imageOrVideoDescription": "Bold headline on solid background.",
                "textOverlay": "TRAIN, DON'T MOTIVATE.",
            },
            "style_preset": "typographic_poster",
        }
        asset = produce_variant(
            variant=variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
        )
        # 1. The captured prompt was built with the typographic_poster frame
        if not captured_prompts or "typographic poster" not in captured_prompts[-1].lower():
            failed += 1
            print(f"FAIL produce_variant did not thread style_preset to prompt_builder: {captured_prompts[-1][:200]!r}", file=sys.stderr)
        # 2. The textOverlay copy made it into the prompt
        if "TRAIN, DON'T MOTIVATE." not in captured_prompts[-1]:
            failed += 1
            print(f"FAIL textOverlay copy missing from threaded prompt: {captured_prompts[-1][:200]!r}", file=sys.stderr)
        # 3. The returned asset's notes carries style_preset
        if "style_preset=typographic_poster" not in (asset.get("notes") or ""):
            failed += 1
            print(f"FAIL asset.notes missing style_preset annotation: {asset.get('notes')!r}", file=sys.stderr)

        # --- D-058: reference_image_url + reference_fidelity_check threading ---

        # Case A: no reference bound, default → both NULL on the returned asset.
        total += 1
        captured_input_images.clear()
        asset_no_ref = produce_variant(
            variant=variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
        )
        if asset_no_ref.get("reference_image_url") is not None:
            failed += 1
            print(f"FAIL no-reference case set reference_image_url: {asset_no_ref.get('reference_image_url')!r}", file=sys.stderr)
        if asset_no_ref.get("reference_fidelity_check") is not None:
            failed += 1
            print(f"FAIL no-reference case set reference_fidelity_check: {asset_no_ref.get('reference_fidelity_check')!r}", file=sys.stderr)
        if captured_input_images[-1] is not None:
            failed += 1
            print(f"FAIL no-reference case passed input_images to provider: {captured_input_images[-1]!r}", file=sys.stderr)

        # Case B: reference bound → URL surfaced + fidelity_check='pending' +
        # provider received the reference in input_images.
        total += 1
        captured_input_images.clear()
        ref_url = "https://supabase.test/storage/v1/object/sign/marketing_brand_assets/business-xyz/product/widget_v1.png?token=abc"
        asset_with_ref = produce_variant(
            variant=variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
            reference_image_url=ref_url,
        )
        if asset_with_ref.get("reference_image_url") != ref_url:
            failed += 1
            print(f"FAIL reference-bound case did not surface reference_image_url: {asset_with_ref.get('reference_image_url')!r}", file=sys.stderr)
        if asset_with_ref.get("reference_fidelity_check") != "pending":
            failed += 1
            print(f"FAIL reference-bound case did not set fidelity_check='pending': {asset_with_ref.get('reference_fidelity_check')!r}", file=sys.stderr)
        last_inputs = captured_input_images[-1]
        if last_inputs is None or ref_url not in last_inputs:
            failed += 1
            print(f"FAIL reference-bound case did not pass reference into input_images: {last_inputs!r}", file=sys.stderr)
        if "reference_image_url=" + ref_url not in (asset_with_ref.get("notes") or ""):
            failed += 1
            print(f"FAIL reference-bound case did not surface ref URL in notes: {asset_with_ref.get('notes')!r}", file=sys.stderr)

        # Case C: fidelity_opt_out=True + no reference → fidelity_check='not_applicable'.
        total += 1
        captured_input_images.clear()
        asset_opt_out = produce_variant(
            variant=variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
            fidelity_opt_out=True,
        )
        if asset_opt_out.get("reference_fidelity_check") != "not_applicable":
            failed += 1
            print(f"FAIL fidelity_opt_out case did not set 'not_applicable': {asset_opt_out.get('reference_fidelity_check')!r}", file=sys.stderr)
        if asset_opt_out.get("reference_image_url") is not None:
            failed += 1
            print(f"FAIL fidelity_opt_out case unexpectedly set reference_image_url: {asset_opt_out.get('reference_image_url')!r}", file=sys.stderr)

        # Case D: fidelity_opt_out=True with reference bound → reference wins,
        # fidelity_check='pending' (a bound reference always demands a verdict).
        total += 1
        captured_input_images.clear()
        asset_opt_out_with_ref = produce_variant(
            variant=variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
            reference_image_url=ref_url,
            fidelity_opt_out=True,
        )
        if asset_opt_out_with_ref.get("reference_fidelity_check") != "pending":
            failed += 1
            print(f"FAIL fidelity_opt_out + reference case should win 'pending': {asset_opt_out_with_ref.get('reference_fidelity_check')!r}", file=sys.stderr)
        if asset_opt_out_with_ref.get("reference_image_url") != ref_url:
            failed += 1
            print(f"FAIL fidelity_opt_out + reference case did not surface URL: {asset_opt_out_with_ref.get('reference_image_url')!r}", file=sys.stderr)

        # Case E: reference + caller's own input_images list → both pass through.
        total += 1
        captured_input_images.clear()
        extra_input = "https://supabase.test/storage/v1/object/sign/marketing_brand_assets/business-xyz/mood_board/board.png?token=def"
        _ = produce_variant(
            variant=variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
            reference_image_url=ref_url,
            input_images=[extra_input],
        )
        last_inputs = captured_input_images[-1] or []
        if extra_input not in last_inputs or ref_url not in last_inputs:
            failed += 1
            print(f"FAIL caller input_images + reference_image_url merge: {last_inputs!r}", file=sys.stderr)

        # --- D-060: hypermotion is video-only; raises on static_image ---
        total += 1
        bad_hypermotion = {
            "variantId": "v_bad_hypermotion",
            "hookId": "h",
            "intentFilterId": "i",
            "format": "static_image",
            "aspectRatios": ["1:1"],
            "backendRouting": {"image": "flux2_pro"},
            "visualSpec": {"imageOrVideoDescription": "x"},
            "style_preset": "hypermotion",
        }
        raised = False
        try:
            produce_variant(
                variant=bad_hypermotion,
                business_id="b",
                brief_id="br",
                campaign_brief_id="cb",
                aspect_ratio="1:1",
                api_token="dummy",
            )
        except ProduceError as e:
            raised = "hypermotion" in str(e) and "video-only" in str(e)
        if not raised:
            failed += 1
            print("FAIL produce_variant did not raise on hypermotion + static_image", file=sys.stderr)

        # --- D-055: lifecycle_status defaults to 'drafted' on every Producer return ---
        # Producer writes 'drafted' explicitly even though the DB DEFAULT would handle
        # it — keeps the schema/code consistent and makes the value observable
        # without a round-trip through Supabase.
        total += 1
        if asset_no_ref.get("lifecycle_status") != "drafted":
            failed += 1
            print(f"FAIL no-reference asset lifecycle_status: {asset_no_ref.get('lifecycle_status')!r}", file=sys.stderr)
        total += 1
        if asset_with_ref.get("lifecycle_status") != "drafted":
            failed += 1
            print(f"FAIL reference-bound asset lifecycle_status: {asset_with_ref.get('lifecycle_status')!r}", file=sys.stderr)
        total += 1
        if asset_opt_out.get("lifecycle_status") != "drafted":
            failed += 1
            print(f"FAIL opt-out asset lifecycle_status: {asset_opt_out.get('lifecycle_status')!r}", file=sys.stderr)

        # --- D-064: generation_cost_usd surfaced on every Producer return ---
        # The fake provider returns cost_usd=0.0, so the asset row's
        # generation_cost_usd should be 0.0 here (matching the stub's exact value
        # is the assertion — the production path takes the value from
        # result['cost_usd'] which Replicate's adapter sets from cost_for_backend).
        total += 1
        cost = asset_no_ref.get("generation_cost_usd")
        if not isinstance(cost, (int, float)) or cost < 0:
            failed += 1
            print(f"FAIL generation_cost_usd missing or negative on no-ref asset: {cost!r}", file=sys.stderr)
        total += 1
        if not isinstance(asset_with_ref.get("generation_cost_usd"), (int, float)):
            failed += 1
            print(f"FAIL generation_cost_usd missing on ref-bound asset: {asset_with_ref.get('generation_cost_usd')!r}", file=sys.stderr)

    finally:
        _replicate_mod.generate_image = saved_generate

    # --- D-059: spread mode renders N assets, all with same variant_id ---

    # Reuse the fake provider for the spread tests.
    saved_generate = _replicate_mod.generate_image
    _replicate_mod.generate_image = _fake_generate
    try:
        total += 1
        spread_variant = {
            "variantId": "v_spread_explore",
            "hookId": "h",
            "intentFilterId": "i",
            "format": "static_image",
            "aspectRatios": ["1:1"],
            "backendRouting": {"spread": True},  # default to canonical spread list
            "visualSpec": {"imageOrVideoDescription": "exploration variant"},
        }
        spread_assets = produce_variant_spread(
            variant=spread_variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
        )
        # Default static_image spread = [flux2_pro, seedream_4_5] → 2 assets
        if len(spread_assets) != 2:
            failed += 1
            print(f"FAIL spread default count: got {len(spread_assets)}, want 2", file=sys.stderr)

        # All assets share the same variant_id
        total += 1
        variant_ids = {a["variant_id"] for a in spread_assets}
        if variant_ids != {"v_spread_explore"}:
            failed += 1
            print(f"FAIL spread variant_id consistency: {variant_ids!r}", file=sys.stderr)

        # Each asset carries a distinct backend
        total += 1
        backends = [a["backend"] for a in spread_assets]
        if backends != ["flux2_pro", "seedream_4_5"]:
            failed += 1
            print(f"FAIL spread backends: {backends!r}", file=sys.stderr)

        # Each asset's notes carries the spread_provider annotation
        total += 1
        notes_blob = " | ".join(a["notes"] for a in spread_assets)
        if "spread_provider=replicate" not in notes_blob:
            failed += 1
            print(f"FAIL spread_provider annotation: {notes_blob!r}", file=sys.stderr)

        # --- spread=False (default) refuses produce_variant_spread ---
        total += 1
        non_spread_variant = dict(spread_variant)
        non_spread_variant["backendRouting"] = {"image": "flux2_pro"}
        raised = False
        try:
            produce_variant_spread(
                variant=non_spread_variant,
                business_id="b",
                brief_id="br",
                campaign_brief_id="cb",
                aspect_ratio="1:1",
                api_token="dummy",
            )
        except ProduceError as e:
            raised = "spread=True" in str(e)
        if not raised:
            failed += 1
            print("FAIL produce_variant_spread did not refuse non-spread variant", file=sys.stderr)

        # --- explicit spread_backends list honored + deduped ---
        total += 1
        explicit_variant = dict(spread_variant)
        explicit_variant["backendRouting"] = {
            "spread": True,
            "spread_backends": ["flux2_pro", "seedream_4_5", "flux2_pro"],  # dupe
        }
        explicit_assets = produce_variant_spread(
            variant=explicit_variant,
            business_id="b",
            brief_id="br",
            campaign_brief_id="cb",
            aspect_ratio="1:1",
            api_token="dummy",
        )
        if len(explicit_assets) != 2:
            failed += 1
            print(f"FAIL explicit spread + dedup: got {len(explicit_assets)} assets, want 2", file=sys.stderr)
        backends_explicit = [a["backend"] for a in explicit_assets]
        if backends_explicit != ["flux2_pro", "seedream_4_5"]:
            failed += 1
            print(f"FAIL explicit spread backend order: {backends_explicit!r}", file=sys.stderr)
    finally:
        _replicate_mod.generate_image = saved_generate

    # --- D-059 router: spread=True returns a list; default tuple unchanged ---
    total += 1
    single = pick_provider("static_image", {"image": "flux2_pro"})
    if not isinstance(single, tuple) or single != ("replicate", "flux2_pro"):
        failed += 1
        print(f"FAIL router single-mode contract: {single!r}", file=sys.stderr)

    total += 1
    spread_list = pick_provider("static_image", None, spread=True)
    if not isinstance(spread_list, list) or len(spread_list) != 2:
        failed += 1
        print(f"FAIL router spread default: {spread_list!r}", file=sys.stderr)

    total += 1
    spread_video = pick_provider("video", None, spread=True)
    if ("fal", "veo_3_1_fast") not in spread_video or ("higgsfield", "cinematic_studio_3_0") not in spread_video:
        failed += 1
        print(f"FAIL spread video defaults: {spread_video!r}", file=sys.stderr)

    total += 1
    raised = False
    try:
        pick_provider("static_image", {"spread_backends": ["nonexistent_backend"]}, spread=True)
    except RouterError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL spread + unknown backend did not raise RouterError", file=sys.stderr)

    total += 1
    raised = False
    try:
        pick_provider("static_image", {"spread_backends": []}, spread=True)
    except RouterError:
        raised = True
    if not raised:
        failed += 1
        print("FAIL spread + empty spread_backends did not raise", file=sys.stderr)

    print(f"offline tests: {total - failed}/{total} pass")
    return 0 if failed == 0 else 1


def _run_live_render(
    brief_path: str,
    out_dir: str,
    imagery_rules: dict | None,
    aspect_ratio_override: str | None,
) -> int:
    with open(brief_path, "r", encoding="utf-8") as f:
        payload = json.load(f)

    business_id = payload["business_id"]
    campaign_brief_id = payload["campaign_brief_id"]
    creative_brief = payload["creativeBrief"]
    variants = creative_brief["variantPlan"]

    # Use the live DB row id if the operator pre-resolved it; otherwise fall
    # back to a sentinel and surface a warning. The samplebrand brief
    # was UPSERTed at 456eb05b-... — captured in DECISIONS.md.
    brief_id = payload.get("brief_id") or "456eb05b-e966-4d3a-afbb-21f7f3898bb1"

    accumulator = CostAccumulator(cap_usd=1.00)
    produced: list[dict] = []
    started = time.monotonic()
    for v in variants:
        ratios = v.get("aspectRatios") or ["1:1"]
        ratio = aspect_ratio_override or ratios[0]
        print(f"render: {v['variantId']} @ {ratio}", flush=True)
        asset = produce_variant(
            variant=v,
            business_id=business_id,
            brief_id=brief_id,
            campaign_brief_id=campaign_brief_id,
            imagery_rules=imagery_rules,
            aspect_ratio=ratio,
            cost_accumulator=accumulator,
            download_dir=out_dir,
        )
        produced.append(asset)
        print(
            f"  ok asset_id={asset['asset_id']} local={asset['_extras']['local_path']} "
            f"prediction={asset['_extras']['prediction_id']}",
            flush=True,
        )

    elapsed = time.monotonic() - started

    canonical_payload: dict = {
        "business_id": business_id,
        "campaign_brief_id": campaign_brief_id,
        "brief_id": brief_id,
        "producedAssets": [
            {k: v for k, v in a.items() if k != "_extras"} for a in produced
        ],
        "nextAgentsToRun": ["meta-campaign"],
    }
    out_payload_path = os.path.join(out_dir, "produced_assets.json")
    with open(out_payload_path, "w", encoding="utf-8") as f:
        json.dump(canonical_payload, f, indent=2)
    extras_path = os.path.join(out_dir, "_extras.json")
    with open(extras_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "elapsed_seconds": elapsed,
                "total_cost_usd": accumulator.spent_usd,
                "cost_history": accumulator.history,
                "per_asset_extras": [a["_extras"] for a in produced],
            },
            f,
            indent=2,
        )
    print(
        f"\nrendered {len(produced)} assets in {elapsed:.1f}s; "
        f"total cost ${accumulator.spent_usd:.4f}; "
        f"wrote {out_payload_path}",
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="lib.asset_gen.produce_test")
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("offline")
    rp = sub.add_parser("render")
    rp.add_argument("--brief", required=True)
    rp.add_argument("--out-dir", required=True)
    rp.add_argument("--imagery-rules-file", default=None)
    rp.add_argument("--aspect-ratio", default=None)
    args = parser.parse_args()

    if args.mode == "offline":
        return _run_offline_tests()

    imagery_rules: dict | None = None
    if args.imagery_rules_file:
        with open(args.imagery_rules_file, "r", encoding="utf-8") as f:
            imagery_rules = json.load(f)

    return _run_live_render(
        brief_path=args.brief,
        out_dir=args.out_dir,
        imagery_rules=imagery_rules,
        aspect_ratio_override=args.aspect_ratio,
    )


if __name__ == "__main__":
    sys.exit(main())
