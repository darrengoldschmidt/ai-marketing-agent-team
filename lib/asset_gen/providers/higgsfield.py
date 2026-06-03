"""
Higgsfield provider — STUB. Cinematic Studio 3.0 + Soul character refs for
Phase 4+ multi-client video work. Wires up when a variant routes to
Higgsfield's CLI backend.

Auth note: Higgsfield uses OAuth (access + refresh tokens), not a static API
key. The `hf` CLI binary at /c/Users/Owner/bin/hf.exe handles bearer auth
internally. AGENT_HIGGSFIELD_TOKEN + AGENT_HIGGSFIELD_REFRESH_TOKEN live in
Vercel env per D-033 (see reference_higgsfield_account.md).
"""

from __future__ import annotations


class HiggsfieldNotImplementedError(NotImplementedError):
    pass


def generate_video(**_kwargs) -> dict:
    raise HiggsfieldNotImplementedError(
        "Higgsfield Cinematic Studio video generation deferred to Phase 4+"
    )
