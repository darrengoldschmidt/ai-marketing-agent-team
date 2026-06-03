"""
Router — picks provider + backend per variant.format + backendRouting.

D-007 model lock-in: image → Replicate (Flux 2 Pro / Seedream 4.5),
video → fal.ai (Veo 3.1 Fast) or Higgsfield (Cinematic Studio), voiceover
→ ElevenLabs (Multilingual v2). Phase 3 first slice only routes image.

D-059 (multi-model spread): `pick_provider(..., spread=True)` returns a
list of (provider, backend) tuples instead of a single tuple. The Producer
iterates over the list, landing N rows with the same variant_id but
distinct backend. Used early in a fresh brand's lifecycle to learn which
model best renders the brand's voice/visual style before locking in.

Stdlib-only. No side effects.
"""

from __future__ import annotations


class RouterError(ValueError):
    pass


_IMAGE_BACKENDS_VIA_REPLICATE = {"flux2_pro", "seedream_4_5"}
_VIDEO_BACKENDS_VIA_FAL = {"veo_3_1_fast"}
_VIDEO_BACKENDS_VIA_HIGGSFIELD = {"cinematic_studio_3_0", "soul"}

# D-059: when spread=True and the caller doesn't supply an explicit
# spread_backends list, the router emits THIS canonical default for the
# variant's format. Operators can override per-business via
# business_profiles.preferred_backends; the Director's brief overrides per
# variant. The defaults exist so a cold-start brand still gets useful
# multi-model exploration without per-config plumbing.
_SPREAD_DEFAULTS = {
    "static_image": [("replicate", "flux2_pro"), ("replicate", "seedream_4_5")],
    "video": [("fal", "veo_3_1_fast"), ("higgsfield", "cinematic_studio_3_0")],
    "voiceover": [("elevenlabs", "elevenlabs_multilingual_v2")],
}


def pick_provider(
    variant_format: str,
    backend_routing: dict | None,
    *,
    spread: bool = False,
):
    """Return (provider, backend_key) — or list[(provider, backend_key), ...] when spread=True.

    provider ∈ {'replicate', 'fal', 'higgsfield', 'elevenlabs'}
    backend_key is the model identifier the provider adapter understands.

    Single-mode (spread=False, default): preserves the pre-D-059 contract —
    returns one tuple. Validates backend against the format's allowed set;
    falls back to canonical default when no backend specified.

    Spread-mode (spread=True): returns a non-empty list of distinct (provider,
    backend) tuples for the Producer to iterate over. The caller may seed
    the list via backend_routing['spread_backends'] (a list of backend
    strings; each is validated and resolved to its provider). When not
    seeded, returns the format's canonical _SPREAD_DEFAULTS entry. The list
    is deduped + order-preserving.

    Raises RouterError for unsupported variant_format / unknown backend /
    empty spread_backends list.
    """
    routing = backend_routing or {}

    # Single-tuple mode (existing contract — unchanged).
    if not spread:
        if variant_format == "static_image":
            backend = routing.get("image") or "flux2_pro"
            if backend in _IMAGE_BACKENDS_VIA_REPLICATE:
                return ("replicate", backend)
            raise RouterError(f"static_image backend {backend!r} not routable")

        if variant_format == "video":
            backend = routing.get("video") or "veo_3_1_fast"
            if backend in _VIDEO_BACKENDS_VIA_FAL:
                return ("fal", backend)
            if backend in _VIDEO_BACKENDS_VIA_HIGGSFIELD:
                return ("higgsfield", backend)
            raise RouterError(f"video backend {backend!r} not routable")

        if variant_format == "voiceover":
            backend = routing.get("voiceover") or "elevenlabs_multilingual_v2"
            return ("elevenlabs", backend)

        raise RouterError(f"unsupported variant format: {variant_format!r}")

    # D-059 spread mode — return a list of (provider, backend) tuples.
    requested = routing.get("spread_backends")
    if requested is not None:
        if not isinstance(requested, list) or not requested:
            raise RouterError(
                "backend_routing.spread_backends must be a non-empty list "
                "when present"
            )
        resolved: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for backend in requested:
            provider = _resolve_provider_for_backend(variant_format, backend)
            pair = (provider, backend)
            if pair in seen:
                continue
            seen.add(pair)
            resolved.append(pair)
        if not resolved:
            raise RouterError(
                f"spread_backends list resolved to empty for variant_format "
                f"{variant_format!r}"
            )
        return resolved

    if variant_format not in _SPREAD_DEFAULTS:
        raise RouterError(
            f"unsupported variant format for spread: {variant_format!r}"
        )
    # Return a fresh copy so callers can't mutate the module-level default.
    return list(_SPREAD_DEFAULTS[variant_format])


def _resolve_provider_for_backend(variant_format: str, backend: str) -> str:
    """Map a single backend identifier to its provider, validating the
    backend belongs to the variant's format. Raises RouterError on miss."""
    if variant_format == "static_image":
        if backend in _IMAGE_BACKENDS_VIA_REPLICATE:
            return "replicate"
        raise RouterError(f"static_image backend {backend!r} not routable")
    if variant_format == "video":
        if backend in _VIDEO_BACKENDS_VIA_FAL:
            return "fal"
        if backend in _VIDEO_BACKENDS_VIA_HIGGSFIELD:
            return "higgsfield"
        raise RouterError(f"video backend {backend!r} not routable")
    if variant_format == "voiceover":
        # Voiceover is single-provider in V1; accept the canonical id.
        if backend == "elevenlabs_multilingual_v2":
            return "elevenlabs"
        raise RouterError(f"voiceover backend {backend!r} not routable")
    raise RouterError(f"unsupported variant format: {variant_format!r}")
