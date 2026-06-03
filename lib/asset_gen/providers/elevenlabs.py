"""
ElevenLabs provider — STUB. Voiceover generation (Multilingual v2) wires up
when a variant has format='voiceover'.

Auth note: ElevenLabs uses a custom header `xi-api-key: <key>` (NOT
Authorization). AGENT_ELEVENLABS_API_KEY in Vercel env per D-033
(see reference_elevenlabs_account.md).
"""

from __future__ import annotations


class ElevenLabsNotImplementedError(NotImplementedError):
    pass


def generate_voiceover(**_kwargs) -> dict:
    raise ElevenLabsNotImplementedError(
        "ElevenLabs voiceover generation deferred to Phase 3 voice slice"
    )
