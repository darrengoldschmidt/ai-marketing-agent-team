"""
Replicate provider — Flux 2 Pro + Seedream 4.5 image generation.

Stdlib-only (urllib + json). The official Replicate Python SDK is NOT a
project dependency to match house style in lib/meta_cli, lib/analytics,
lib/compliance_lint (zero pip installs). REST API contract:
    POST /v1/models/{owner}/{name}/predictions   # body {"input": {...}}
                                                 # `Prefer: wait=N` enables
                                                 # synchronous completion up
                                                 # to N seconds
    GET  /v1/predictions/{id}                    # poll for terminal status

Models per D-007 lock-in:
    flux2_pro      → black-forest-labs/flux-2-pro      ($0.04 / image)
    seedream_4_5   → bytedance/seedream-4              ($0.04 / image)

Input schema verified live 2026-05-14 via GET /v1/models/black-forest-labs/flux-2-pro:
    prompt str
    aspect_ratio enum ['match_input_image','custom','1:1','16:9','3:2','2:3',
                       '4:5','5:4','9:16','3:4','4:3']
    resolution enum ['match_input_image','0.5 MP','1 MP','2 MP','4 MP']
    output_format enum ['webp','jpg','png']
    safety_tolerance int (default 2; range 1..6 per Replicate docs)
    seed int, width int, height int, input_images array, output_quality int
NOTE: no negative_prompt field. All constraints baked into the positive
prompt by lib.asset_gen.prompt_builder.

API token never hardcoded — read from os.environ["AGENT_REPLICATE_API_TOKEN"]
(persisted in Vercel env on the coaching-website project per D-033).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request


REPLICATE_API_BASE = "https://api.replicate.com/v1"


_MODEL_OWNER_NAME = {
    "flux2_pro": ("black-forest-labs", "flux-2-pro"),
    "seedream_4_5": ("bytedance", "seedream-4"),
}


# Per-unit cost in USD. Source: reference_replicate_account.md (2026-05-13
# pricing snapshot). Refresh if Replicate publishes a price change.
_MODEL_COST_USD = {
    "flux2_pro": 0.04,
    "seedream_4_5": 0.04,
}


class ReplicateError(RuntimeError):
    pass


def generate_image(
    *,
    backend: str,
    prompt: str,
    aspect_ratio: str,
    api_token: str,
    seed: int | None = None,
    safety_tolerance: int = 2,
    resolution: str = "1 MP",
    output_format: str = "png",
    poll_timeout_seconds: int = 300,
    poll_interval_seconds: float = 2.0,
    input_images: list[str] | None = None,
) -> dict:
    """Synchronously run a Replicate image-generation prediction.

    Returns a dict:
        url: str               public URL to the rendered asset (short TTL)
        cost_usd: float        per-unit cost charged
        provider: 'replicate'
        model: 'owner/name'    canonical Replicate model identifier
        seed: int | None       seed actually used by Replicate
        prediction_id: str     Replicate prediction id (for traceability)
        metadata: dict         created_at / started_at / completed_at / version

    Raises ReplicateError on HTTP error, terminal-non-success status, or
    poll timeout.
    """
    if backend not in _MODEL_OWNER_NAME:
        raise ReplicateError(f"unknown backend: {backend!r}")
    owner, name = _MODEL_OWNER_NAME[backend]

    body_in: dict = {
        "input": {
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "output_format": output_format,
            "safety_tolerance": safety_tolerance,
        }
    }
    if seed is not None:
        body_in["input"]["seed"] = int(seed)
    if input_images:
        body_in["input"]["input_images"] = list(input_images)

    create_url = f"{REPLICATE_API_BASE}/models/{owner}/{name}/predictions"
    create_req = urllib.request.Request(
        create_url,
        data=json.dumps(body_in).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Prefer": "wait=60",
        },
    )
    try:
        with urllib.request.urlopen(create_req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read()[:500]
        raise ReplicateError(
            f"replicate POST {create_url} → HTTP {e.code}: {detail!r}"
        ) from e

    prediction_id = body.get("id")
    status = body.get("status")
    output = body.get("output")

    deadline = time.monotonic() + poll_timeout_seconds
    while status in ("starting", "processing"):
        if time.monotonic() > deadline:
            raise ReplicateError(
                f"replicate prediction {prediction_id} timed out after "
                f"{poll_timeout_seconds}s"
            )
        time.sleep(poll_interval_seconds)
        poll_req = urllib.request.Request(
            f"{REPLICATE_API_BASE}/predictions/{prediction_id}",
            headers={"Authorization": f"Bearer {api_token}"},
        )
        try:
            with urllib.request.urlopen(poll_req, timeout=30) as r:
                body = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read()[:500]
            raise ReplicateError(
                f"replicate GET prediction {prediction_id} → HTTP {e.code}: {detail!r}"
            ) from e
        status = body.get("status")
        output = body.get("output")

    if status != "succeeded":
        raise ReplicateError(
            f"replicate prediction {prediction_id} status={status}: "
            f"error={body.get('error') or body!r}"
        )

    if isinstance(output, list):
        result_url = output[0] if output else None
    elif isinstance(output, str):
        result_url = output
    else:
        result_url = None
    if not result_url:
        raise ReplicateError(
            f"replicate prediction {prediction_id} succeeded but output empty: {body!r}"
        )

    used_seed = body.get("input", {}).get("seed")

    return {
        "url": result_url,
        "cost_usd": _MODEL_COST_USD[backend],
        "provider": "replicate",
        "model": f"{owner}/{name}",
        "seed": used_seed,
        "prediction_id": prediction_id,
        "metadata": {
            "created_at": body.get("created_at"),
            "started_at": body.get("started_at"),
            "completed_at": body.get("completed_at"),
            "version": body.get("version"),
        },
    }


def download_url(url: str, dest_path: str) -> None:
    """Download a Replicate output URL to disk. Replicate signed URLs expire
    within ~1 hour, so we persist bytes durably for downstream consumers."""
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=60) as r, open(dest_path, "wb") as f:
        f.write(r.read())


def cost_for_backend(backend: str) -> float:
    """Return per-unit USD cost for a known backend. Raises KeyError if
    unknown — caller must keep the lock-in list and the cost table in sync."""
    return _MODEL_COST_USD[backend]
