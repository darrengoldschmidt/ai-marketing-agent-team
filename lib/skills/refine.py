"""
lib.skills.refine — D-053 skill self-improvement contract module.

This module has TWO halves, exactly like lib/asset_gen/fidelity_check.py:

1. PREPARATION (deterministic, pure Python).
   `prepare_refinement_input(current_skill, unprocessed_revisions)` -> dict
   Builds the subagent dispatch payload from a single active skill row + the
   accumulated unprocessed skill_revisions rows for that skill. The
   orchestrator (.claude/commands/run-pipeline.md mode=skill_refinement)
   reads this output and dispatches the Sonnet subagent with it.

2. ACTIVATION (subagent-only, NOT callable from pure Python).
   The Sonnet-driven prompt-rewriting runs as a Claude Code subagent dispatch
   per D-040 (subscription-billed; no Anthropic API call from the project's
   perspective). The subagent reads the prepared input, proposes a version + 1
   prompt_template + change rationale, and returns a structured JSON. The
   orchestrator INSERTs the proposed creative_skills row (activated_at=NULL,
   version=N+1), routes through send_approval_email Edge Function, and on
   operator approval flips activated_at + retires the prior version + marks
   the source revisions applied_to_skill_version in the SAME transaction.

This module documents that contract (see REFINEMENT_SUBAGENT_CONTRACT below)
and provides `apply_refinement_activation(...)` which the orchestrator calls
to land the new row in the DB AFTER operator approval. The actual subagent
invocation lives in the orchestrator, NOT here.

Why split? Same reason as fidelity_check.py: the Claude Code subagent
surface is only available from inside an Agent tool invocation. Pure Python
sees no path to a model. Splitting deterministic preparation from
subagent-only refinement makes the contract clean and matches the
competitive-recon / fidelity_check split.

Stdlib-only.
"""

from __future__ import annotations

from typing import Callable


class RefineError(ValueError):
    pass


# ─────────────────────────────────────────────────────────────────────────────
# Half 1: deterministic preparation (orchestrator-callable, pure Python)
# ─────────────────────────────────────────────────────────────────────────────


def prepare_refinement_input(
    current_skill: dict,
    unprocessed_revisions: list[dict],
) -> dict:
    """Build the subagent dispatch payload for one skill's refinement pass.

    Args:
      current_skill: a marketing.creative_skills row (the active version —
        activated_at IS NOT NULL, retired_at IS NULL). Required keys:
          - skill_id
          - name
          - version
          - prompt_template
          - style_preset
          - backend
          - aspect_ratio
          - business_id (may be NULL for template-level)
      unprocessed_revisions: marketing.skill_revisions rows where
        applied_to_skill_version IS NULL. Must be non-empty (caller checks
        before calling — refinement with zero pending signals is wasted spend).

    Returns:
      dict shaped for subagent consumption:
        {
          "current": {<skill row trimmed to refinement-relevant fields>},
          "pending_signals": [
            {
              "revision_id", "source", "feedback_text",
              "original_prompt", "revised_prompt", "applied_to_asset_id",
              "skill_version_at_capture", "created_at",
            },
            ...
          ],
          "version_n_plus_1": current.version + 1,
          "instructions_anchor": "REFINEMENT_SUBAGENT_CONTRACT",
        }

    No side effects. Pure read.

    Raises:
      RefineError if current_skill is malformed or unprocessed_revisions is empty.
    """
    if not isinstance(current_skill, dict):
        raise RefineError("current_skill must be a dict")
    if not isinstance(unprocessed_revisions, list) or not unprocessed_revisions:
        raise RefineError(
            "unprocessed_revisions must be a non-empty list — calling refinement "
            "with zero pending signals wastes subagent dispatch."
        )

    required = (
        "skill_id", "name", "version", "prompt_template",
        "style_preset", "backend", "aspect_ratio",
    )
    missing = [k for k in required if not current_skill.get(k)]
    if missing:
        raise RefineError(f"current_skill missing required fields: {missing}")

    if int(current_skill["version"]) < 1:
        raise RefineError("current_skill.version must be >= 1")

    # Pass each revision through with only the refinement-relevant keys. We
    # intentionally drop applied_to_skill_version + notes columns — the subagent
    # doesn't need them, and trimming the payload reduces context bloat.
    keep_keys = (
        "revision_id", "source", "feedback_text",
        "original_prompt", "revised_prompt", "applied_to_asset_id",
        "skill_version_at_capture", "created_at",
    )
    trimmed = []
    for r in unprocessed_revisions:
        if not isinstance(r, dict):
            continue
        trimmed.append({k: r.get(k) for k in keep_keys})

    if not trimmed:
        raise RefineError("unprocessed_revisions contained no valid dict rows")

    return {
        "current": {
            "skill_id": current_skill["skill_id"],
            "name": current_skill["name"],
            "version": int(current_skill["version"]),
            "prompt_template": current_skill["prompt_template"],
            "style_preset": current_skill["style_preset"],
            "backend": current_skill["backend"],
            "aspect_ratio": current_skill["aspect_ratio"],
            "business_id": current_skill.get("business_id"),
            "description": current_skill.get("description"),
            "reference_image_url": current_skill.get("reference_image_url"),
        },
        "pending_signals": trimmed,
        "version_n_plus_1": int(current_skill["version"]) + 1,
        "instructions_anchor": "REFINEMENT_SUBAGENT_CONTRACT",
    }


# ─────────────────────────────────────────────────────────────────────────────
# Half 2: subagent contract + activation transaction
# ─────────────────────────────────────────────────────────────────────────────


REFINEMENT_SUBAGENT_CONTRACT = """\
D-053 skill-refinement subagent contract.

The orchestrator dispatches a subagent (via the Agent tool) with the
prepared input from prepare_refinement_input(...). The subagent's job is to
propose a version + 1 prompt_template that addresses EVERY entry in
pending_signals coherently, returning a structured JSON.

PROMPT TEMPLATE (the orchestrator wraps the JSON payload below this header):

    You are refining a Claude Code agent-system creative skill. A skill is a
    reusable prompt template for image/video generation. The operator has
    accumulated feedback on this skill's outputs; your job is to propose a
    revised prompt_template that incorporates the feedback while preserving
    the skill's identity.

    Read the JSON payload below. Output EXACTLY one line of JSON, no
    commentary, no markdown fences:

      {
        "revised_prompt_template": "<the new prompt template>",
        "change_rationale": "<1-3 sentences explaining what changed and why>",
        "addressed_revision_ids": ["<revision_id from each pending_signal>", ...]
      }

    Constraints:
    - revised_prompt_template MUST address every pending_signal you saw.
    - DO NOT drop the skill's identity — same style_preset, same product /
      subject focus, same brand voice. Refinement is incremental, not a rewrite.
    - DO NOT cite specific operator names, brand names, or product names that
      are not already in the current prompt_template.
    - DO NOT inflate the prompt with redundant adjectives. The Producer's
      prompt_builder will reject hand-wavy bloat.

OUTPUT PARSING:
    The orchestrator validates the JSON shape, then INSERTs a new
    creative_skills row with version=version_n_plus_1, activated_at=NULL
    (draft), description prepended with change_rationale, and the
    addressed_revision_ids tracked for the activation transaction.

ACTIVATION TRANSACTION (operator-approval phase):
    On operator approval (via the email Edge Function — future Phase 5.x),
    apply_refinement_activation(...) runs the activation TX:
      1. UPDATE the new creative_skills row: activated_at = now()
      2. UPDATE the prior version's creative_skills row: retired_at = now()
      3. UPDATE every skill_revisions row in addressed_revision_ids:
         applied_to_skill_version = version_n_plus_1
    All three writes happen in the same TX — partial application is a
    contract bug.
"""


def apply_refinement_activation(
    *,
    new_version_skill_id: str,
    prior_version_skill_id: str,
    addressed_revision_ids: list[str],
    new_version: int,
    execute_sql: Callable[[str], object],
) -> str:
    """Run the activation TX after operator approval.

    **Updated 2026-05-18 — calls marketing.activate_skill_v2 RPC** instead of
    building the multi-statement BEGIN..COMMIT inline. The RPC (migration
    20260518000000_activate_skill_v2_rpc.sql) wraps the three writes
    (retire prior + activate new + close addressed revisions) in a single
    atomic plpgsql TX, eliminating the V1 partial-failure concern. The
    `addressed_revision_ids` parameter is no longer used to build an IN-list
    on the SQL side — the RPC's WHERE clause selects revisions by
    `skill_id = prior AND applied_to_skill_version IS NULL AND
    skill_version_at_capture <= prior.version`, which is the same selection
    the orchestrator made when assembling the signal list. The parameter is
    kept in the signature for backward-compat + audit traceability (logged
    in the returned SQL string).

    Args:
      new_version_skill_id: the marketing.creative_skills row ID of the
        proposed-and-now-approved version N+1.
      prior_version_skill_id: the marketing.creative_skills row ID of the
        previously-active version N (about to be retired).
      addressed_revision_ids: kept for backward-compat / audit logging; not
        used by the RPC. The RPC selects by predicate.
      new_version: integer version number (N+1) being activated. Kept for
        audit logging; the RPC reads the new row's version directly.
      execute_sql: callable that runs the SQL via Supabase MCP.

    Returns:
      The SQL string executed, for audit logging at the caller. Includes the
      `addressed_revision_ids` count in a comment for forensic traceability.

    Raises:
      RefineError on empty inputs or version <= 1.
    """
    if not new_version_skill_id or not prior_version_skill_id:
        raise RefineError("both skill IDs must be non-empty")
    if new_version < 2:
        raise RefineError(f"new_version must be >= 2, got {new_version!r}")

    new_q = new_version_skill_id.replace("'", "''")
    prior_q = prior_version_skill_id.replace("'", "''")
    audit_count = len([r for r in addressed_revision_ids if r])

    # Single atomic call. The RPC validates inputs + races + version chain;
    # raises plpgsql exceptions on violation that propagate through PostgREST
    # as PG error responses. The orchestrator catches and surfaces them.
    sql = (
        f"-- D-053 atomic activation via marketing.activate_skill_v2 RPC. "
        f"-- caller-supplied addressed_revision_ids count (for audit): "
        f"{audit_count}\n"
        f"SELECT * FROM marketing.activate_skill_v2("
        f"'{new_q}'::uuid, '{prior_q}'::uuid);"
    )

    execute_sql(sql)
    return sql
