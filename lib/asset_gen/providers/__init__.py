"""Provider adapters for the Phase 3 Producer.

Each module exposes a `generate_*` function returning a dict with at minimum:
    {url, cost_usd, provider, model, seed, prediction_id, metadata}

Phase 3 first slice ships replicate only; fal / higgsfield / elevenlabs are
NotImplementedError stubs.
"""
