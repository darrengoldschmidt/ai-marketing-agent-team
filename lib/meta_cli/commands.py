"""
Meta Ads CLI command construction (D-004 single-chokepoint helper).

Stdlib-only. Pure offline. Mirrors the verified `meta ads ...` CLI syntax
from `7agentsPlan.md` §6 + the user-memory reference card
(reference_meta_ads_cli.md, captured Apr 2026 at CLI launch).

THIS MODULE NEVER INVOKES THE CLI. It only builds the command string. Shell
invocation is the Approval/Execution agent's exclusive surface per D-004 —
this helper exists so the canonical CLI shape lives in one file and the
Approval/Execution agent can re-mint the command at CLI invocation time as
defense-in-depth against drift between `cli_command_preview` (captured at
approval-card-emission time) and the post-approval state.

Public entry points
-------------------
build_command(action_type, payload) -> str
    Return the canonical `meta ads ...` command string for the given
    (action_type, payload) tuple. Payload schema is action-type-specific —
    see ACTION_TYPE_SHAPES below for the keys each action_type requires.
    Raises CommandBuildError on missing required keys or unknown action_type.

validate_command_naming(command, pattern) -> bool
    Return True iff every quoted `--name <X>` token's value matches `pattern`
    (a regex string). The Approval/Execution agent runs this against the
    business-configured D-012 naming regex BEFORE shell invocation — a
    mismatch refuses the action with failure_kind='naming_regex_mismatch'.

Verified CLI conventions (mirror 7agentsPlan.md §6 and the user-memory card):
    - Binary `meta ads ...` (space-separated, singular nouns).
    - --output json on every command; --no-input --force for unattended.
    - IDs are POSITIONAL on update/get/delete (not --campaign-id flags),
      EXCEPT insights, which uses --campaign_id / --ad_id / --adset_id
      with UNDERSCORES.
    - Budget / bid in MINOR units (5000 = $50.00).
    - Resources created PAUSED by default; LAUNCH flips status to ACTIVE in
      a separate command (handled by build_command on LAUNCH_META_CAMPAIGN
      via a multi-line string).
"""

from __future__ import annotations

import re
import shlex
from typing import Any


class CommandBuildError(ValueError):
    """Raised when build_command is called with an unknown action_type or
    missing required payload keys."""


# Common flags appended to every command. --output json so stdout is
# machine-parseable; --no-input --force so the unattended-after-approval
# invocation does not hang on a prompt.
_GLOBAL_FLAGS = "--output json --no-input --force"


# Required payload keys per action_type. The orchestrator's cross-check
# layer ensures these keys are present BEFORE build_command runs; this map
# is the second defense (and the documentation of the shape).
ACTION_TYPE_SHAPES: dict[str, tuple[str, ...]] = {
    "CREATE_PAUSED_META_CAMPAIGN": (
        "campaign_name",
        "objective",
        "daily_budget_minor",
    ),
    "CREATE_META_AD_SET_DRAFT": (
        "campaign_id",
        "ad_set_name",
        "optimization_goal",
        "billing_event",
        "bid_amount_minor",
        "targeting_countries",
    ),
    "CREATE_META_AD_CREATIVE_DRAFT": (
        "creative_name",
        "page_id",
        "image_path",
        "primary_text",
        "headline",
        "link_url",
        "call_to_action",
    ),
    "CREATE_META_AD_DRAFT": (
        "ad_set_id",
        "ad_name",
        "creative_id",
    ),
    "EDIT_META_AD_DRAFT": (
        "ad_id",
        "creative_id",
    ),
    "EDIT_META_AD_SET_BUDGET": (
        "ad_set_id",
        "new_daily_budget_minor",
    ),
    "DUPLICATE_META_AD": (
        "ad_set_id",
        "source_creative_id",
        "new_ad_name",
    ),
    "LAUNCH_META_CAMPAIGN": (
        "campaign_id",
        "ad_set_id",
        "ad_id",
    ),
    "PAUSE_META_CAMPAIGN": (
        "campaign_id",
    ),
    "PAUSE_META_AD": (
        "ad_id",
    ),
    # EMERGENCY_PAUSE maps to the same CLI shape as PAUSE_META_AD or
    # PAUSE_META_CAMPAIGN — the distinction is enforced at the agent layer
    # (rule_id origin = compliance_lint or human, EDIT_LOCKOUT bypass
    # permitted), NOT at the CLI shape layer.
    "EMERGENCY_PAUSE": (
        "target_kind",  # "campaign" or "ad"
        "target_id",
    ),
    "PULL_META_PERFORMANCE": (
        "campaign_id",
        "date_preset",
    ),
    # ANALYTICS_SUMMARY has no CLI invocation — the agent returns a sentinel
    # so callers know to write execution_result.notes and skip the shell.
    "ANALYTICS_SUMMARY": (),
}


# ─────────────────────────────────────────────────────────────────────────────
# Builders
# ─────────────────────────────────────────────────────────────────────────────


def _require(payload: dict[str, Any], keys: tuple[str, ...], action_type: str) -> None:
    missing = [k for k in keys if k not in payload]
    if missing:
        raise CommandBuildError(
            f"build_command({action_type}): missing required payload keys: "
            f"{sorted(missing)}"
        )


def _q(s: Any) -> str:
    """Quote a value for the shell. Uses shlex.quote so embedded spaces and
    quote characters do not break the CLI parser. We render with double
    quotes for visual consistency with 7agentsPlan.md examples when the
    value has no special chars; shlex.quote may emit single quotes when
    needed — that is fine, both forms are valid shell."""
    return shlex.quote(str(s))


def _build_create_paused_meta_campaign(payload: dict[str, Any]) -> str:
    return (
        f"meta ads campaign create "
        f"--name {_q(payload['campaign_name'])} "
        f"--objective {_q(payload['objective'])} "
        f"--daily-budget {int(payload['daily_budget_minor'])} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_create_meta_ad_set_draft(payload: dict[str, Any]) -> str:
    # campaign_id is POSITIONAL after the noun + verb.
    return (
        f"meta ads adset create {_q(payload['campaign_id'])} "
        f"--name {_q(payload['ad_set_name'])} "
        f"--optimization-goal {_q(payload['optimization_goal'])} "
        f"--billing-event {_q(payload['billing_event'])} "
        f"--bid-amount {int(payload['bid_amount_minor'])} "
        f"--targeting-countries {_q(payload['targeting_countries'])} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_create_meta_ad_creative_draft(payload: dict[str, Any]) -> str:
    return (
        f"meta ads creative create "
        f"--name {_q(payload['creative_name'])} "
        f"--page-id {_q(payload['page_id'])} "
        f"--image {_q(payload['image_path'])} "
        f"--body {_q(payload['primary_text'])} "
        f"--title {_q(payload['headline'])} "
        f"--link-url {_q(payload['link_url'])} "
        f"--call-to-action {_q(payload['call_to_action'])} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_create_meta_ad_draft(payload: dict[str, Any]) -> str:
    return (
        f"meta ads ad create {_q(payload['ad_set_id'])} "
        f"--name {_q(payload['ad_name'])} "
        f"--creative-id {_q(payload['creative_id'])} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_edit_meta_ad_draft(payload: dict[str, Any]) -> str:
    return (
        f"meta ads ad update {_q(payload['ad_id'])} "
        f"--creative-id {_q(payload['creative_id'])} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_edit_meta_ad_set_budget(payload: dict[str, Any]) -> str:
    return (
        f"meta ads adset update {_q(payload['ad_set_id'])} "
        f"--daily-budget {int(payload['new_daily_budget_minor'])} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_duplicate_meta_ad(payload: dict[str, Any]) -> str:
    # The reference card notes that the CLI may not expose a duplicate
    # subcommand; agents synthesize via `ad create` with a known creative_id
    # plus a `_v2`-suffixed name. We canonicalize to that shape here.
    return (
        f"meta ads ad create {_q(payload['ad_set_id'])} "
        f"--name {_q(payload['new_ad_name'])} "
        f"--creative-id {_q(payload['source_creative_id'])} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_launch_meta_campaign(payload: dict[str, Any]) -> str:
    # LAUNCH requires flipping THREE levels to ACTIVE. We return all three
    # commands joined with newlines so the caller can split + invoke each
    # one, capturing exit codes independently.
    cmd_campaign = (
        f"meta ads campaign update {_q(payload['campaign_id'])} "
        f"--status ACTIVE {_GLOBAL_FLAGS}"
    )
    cmd_adset = (
        f"meta ads adset update {_q(payload['ad_set_id'])} "
        f"--status ACTIVE {_GLOBAL_FLAGS}"
    )
    cmd_ad = (
        f"meta ads ad update {_q(payload['ad_id'])} "
        f"--status ACTIVE {_GLOBAL_FLAGS}"
    )
    return "\n".join([cmd_campaign, cmd_adset, cmd_ad])


def _build_pause_meta_campaign(payload: dict[str, Any]) -> str:
    return (
        f"meta ads campaign update {_q(payload['campaign_id'])} "
        f"--status PAUSED {_GLOBAL_FLAGS}"
    )


def _build_pause_meta_ad(payload: dict[str, Any]) -> str:
    return (
        f"meta ads ad update {_q(payload['ad_id'])} "
        f"--status PAUSED {_GLOBAL_FLAGS}"
    )


def _build_emergency_pause(payload: dict[str, Any]) -> str:
    target_kind = payload["target_kind"]
    if target_kind == "campaign":
        return _build_pause_meta_campaign({"campaign_id": payload["target_id"]})
    if target_kind == "ad":
        return _build_pause_meta_ad({"ad_id": payload["target_id"]})
    raise CommandBuildError(
        f"build_command(EMERGENCY_PAUSE): target_kind must be 'campaign' or "
        f"'ad', got {target_kind!r}"
    )


def _build_pull_meta_performance(payload: dict[str, Any]) -> str:
    # NOTE: --campaign_id uses UNDERSCORE (not hyphen) on the insights
    # subcommand. Same for --ad_id and --adset_id. This is a load-bearing
    # quirk of the CLI surface; do not "fix" the underscore.
    fields = "spend,impressions,reach,clicks,ctr,cpc,actions,cost_per_action_type"
    return (
        f"meta ads insights get "
        f"--campaign_id {_q(payload['campaign_id'])} "
        f"--date-preset {_q(payload['date_preset'])} "
        f"--fields {fields} "
        f"{_GLOBAL_FLAGS}"
    )


def _build_analytics_summary(payload: dict[str, Any]) -> str:
    # No CLI invocation — return a sentinel string the agent recognizes.
    # The Approval/Execution agent skips the shell when build_command
    # returns this sentinel.
    return "# ANALYTICS_SUMMARY — no CLI invocation; agent writes execution_result.notes only"


_BUILDERS = {
    "CREATE_PAUSED_META_CAMPAIGN": _build_create_paused_meta_campaign,
    "CREATE_META_AD_SET_DRAFT": _build_create_meta_ad_set_draft,
    "CREATE_META_AD_CREATIVE_DRAFT": _build_create_meta_ad_creative_draft,
    "CREATE_META_AD_DRAFT": _build_create_meta_ad_draft,
    "EDIT_META_AD_DRAFT": _build_edit_meta_ad_draft,
    "EDIT_META_AD_SET_BUDGET": _build_edit_meta_ad_set_budget,
    "DUPLICATE_META_AD": _build_duplicate_meta_ad,
    "LAUNCH_META_CAMPAIGN": _build_launch_meta_campaign,
    "PAUSE_META_CAMPAIGN": _build_pause_meta_campaign,
    "PAUSE_META_AD": _build_pause_meta_ad,
    "EMERGENCY_PAUSE": _build_emergency_pause,
    "PULL_META_PERFORMANCE": _build_pull_meta_performance,
    "ANALYTICS_SUMMARY": _build_analytics_summary,
}


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────


def build_command(action_type: str, payload: dict[str, Any]) -> str:
    """Return the canonical `meta ads ...` command string for the given
    (action_type, payload) tuple.

    Raises CommandBuildError on unknown action_type or missing required keys.
    """
    if action_type not in _BUILDERS:
        raise CommandBuildError(
            f"build_command: unknown action_type {action_type!r}. Known: "
            f"{sorted(_BUILDERS.keys())}"
        )
    _require(payload, ACTION_TYPE_SHAPES[action_type], action_type)
    return _BUILDERS[action_type](payload)


# Regex that finds quoted name values: --name "<value>" or --name '<value>'.
# Captures the value between the outer quote characters. shlex.quote on a
# whitespace-free token may emit the bare token without quotes; the regex
# also handles that case via the alternation in the third group.
_NAME_FLAG_PATTERN = re.compile(
    r"--name\s+(?:\"([^\"]*)\"|'([^']*)'|(\S+))"
)


def validate_command_naming(command: str, pattern: str) -> bool:
    """Return True iff every `--name <X>` token's value in `command` matches
    `pattern` (a regex string).

    `pattern` is the business-configured D-012 naming regex (default per
    7agentsPlan.md is `^[A-Z]{2,4}_[A-Za-z0-9]+_[A-Z]+_[0-9]{8}(_v[0-9]+)?$`
    for campaigns; analogous shapes for ad sets and ads — same pattern unless
    business_profiles.naming_pattern_overrides specifies a different one).

    If the command contains no --name flags at all (e.g., a PAUSE or LAUNCH
    update command), this returns True — there is no name to validate.

    A False return is the deterministic guardrail trigger: the agent refuses
    the action with status='blocked_by_guardrail',
    failure_kind='naming_regex_mismatch'.
    """
    try:
        compiled = re.compile(pattern)
    except re.error:
        # A malformed pattern is itself a config error — refuse defensively.
        return False
    matches = _NAME_FLAG_PATTERN.findall(command)
    if not matches:
        return True
    for groups in matches:
        # Pick whichever capture group is non-empty.
        name_value = next((g for g in groups if g), "")
        if not compiled.match(name_value):
            return False
    return True
