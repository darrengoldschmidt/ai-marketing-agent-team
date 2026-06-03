"""
lib/asset_gen — Phase 3 Producer (D-019).

Mechanical asset generation: takes one CreativeBrief variant + business
imagery_rules + cost-cap, returns a ProducedAssets-schema-shaped row by
calling the appropriate provider (Replicate / fal.ai / Higgsfield /
ElevenLabs).

Phase 3 first slice scope (2026-05-14):
  - static_image only (Replicate Flux 2 Pro)
  - 1:1 aspect ratio only (other ratios deferred to next slice)
  - Cost cap from business_profile.daily_spend_cap (default $5)
  - Imagery rules baked into the positive prompt (Flux 2 Pro on Replicate
    does NOT expose a negative_prompt field, verified via /v1/models GET)

Stubs for fal / higgsfield / elevenlabs raise NotImplementedError until the
video + voiceover slices land.

Public API:
    produce_variant(variant, business_id, brief_id, ...) -> dict
        Renders one variant at one aspect ratio. Returns a dict shaped for
        schemas/ProducedAssets.schema.json ProducedAsset entry, plus
        an `_extras` key carrying provider metadata not in the schema.
"""

from .produce import (
    CostAccumulator,
    CostCapHalt,
    ProduceError,
    produce_variant,
)

__all__ = [
    "CostAccumulator",
    "CostCapHalt",
    "ProduceError",
    "produce_variant",
]
