"""
fal.ai provider — STUB. Phase 3 first slice ships Replicate static_image only;
video generation (Veo 3.1 Fast on fal.ai per D-007) wires up in the next slice
once we have a video variant to render.

Auth note for the future implementation: fal.ai uses `Authorization: Key
<uuid>:<secret>` (NOT `Bearer`) — see reference_falai_account.md. Token lives
in AGENT_FAL_API_KEY per D-033.
"""

from __future__ import annotations


class FalNotImplementedError(NotImplementedError):
    pass


def generate_video(**_kwargs) -> dict:
    raise FalNotImplementedError(
        "fal.ai video generation (Veo 3.1 Fast) deferred to Phase 3 video slice"
    )


def generate_image(**_kwargs) -> dict:
    raise FalNotImplementedError(
        "fal.ai image fallback deferred to Phase 3 video slice"
    )
