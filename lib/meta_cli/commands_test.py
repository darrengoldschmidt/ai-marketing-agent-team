"""
Smoke test for lib/meta_cli/commands.py.

One round-trip per action_type — canonical payload → known command string.
Plus a few sanity cases for validate_command_naming (the D-012 deterministic
naming-regex guardrail surface).

Run via:
    python -m lib.meta_cli.commands_test
"""

from __future__ import annotations

import sys

from .commands import (
    ACTION_TYPE_SHAPES,
    CommandBuildError,
    build_command,
    validate_command_naming,
)


# Default D-012 campaign naming pattern from 7agentsPlan.md. Used in both the
# matching + non-matching naming validator cases.
DEFAULT_CAMPAIGN_NAMING_PATTERN = (
    r"^[A-Z]{2,4}_[A-Za-z0-9]+_[A-Z]+_[0-9]{8}(_v[0-9]+)?$"
)


# Canonical valid payloads, one per action_type. Each carries the keys
# ACTION_TYPE_SHAPES declares + values shaped to satisfy the pattern.
CANONICAL_PAYLOADS: dict[str, dict] = {
    "CREATE_PAUSED_META_CAMPAIGN": {
        "campaign_name": "TB_PodcastShow_LEADS_20260512_v1",
        "objective": "OUTCOME_LEADS",
        "daily_budget_minor": 2500,
    },
    "CREATE_META_AD_SET_DRAFT": {
        "campaign_id": "meta_campaign_001",
        "ad_set_name": "TB_PodcastShow_LEADS_20260512_v1_adset01",
        "optimization_goal": "OFFSITE_CONVERSIONS",
        "billing_event": "IMPRESSIONS",
        "bid_amount_minor": 500,
        "targeting_countries": "US",
    },
    "CREATE_META_AD_CREATIVE_DRAFT": {
        "creative_name": "TB_PodcastShow_LEADS_20260512_creative01",
        "page_id": "page_placeholder",
        "image_path": "/tmp/asset_v01.png",
        "primary_text": "New show drops Friday. Listen to the trailer.",
        "headline": "New season drop",
        "link_url": "https://example.test/show1?utm_source=meta",
        "call_to_action": "LISTEN_NOW",
    },
    "CREATE_META_AD_DRAFT": {
        "ad_set_id": "meta_adset_001",
        "ad_name": "TB_PodcastShow_LEADS_20260512_ad01",
        "creative_id": "meta_creative_001",
    },
    "EDIT_META_AD_DRAFT": {
        "ad_id": "meta_ad_001",
        "creative_id": "meta_creative_002",
    },
    "EDIT_META_AD_SET_BUDGET": {
        "ad_set_id": "meta_adset_001",
        "new_daily_budget_minor": 3000,
    },
    "DUPLICATE_META_AD": {
        "ad_set_id": "meta_adset_001",
        "source_creative_id": "meta_creative_001",
        "new_ad_name": "TB_PodcastShow_LEADS_20260512_ad01_v2",
    },
    "LAUNCH_META_CAMPAIGN": {
        "campaign_id": "meta_campaign_001",
        "ad_set_id": "meta_adset_001",
        "ad_id": "meta_ad_001",
    },
    "PAUSE_META_CAMPAIGN": {
        "campaign_id": "meta_campaign_001",
    },
    "PAUSE_META_AD": {
        "ad_id": "meta_ad_001",
    },
    "EMERGENCY_PAUSE": {
        "target_kind": "ad",
        "target_id": "meta_ad_001",
    },
    "PULL_META_PERFORMANCE": {
        "campaign_id": "meta_campaign_001",
        "date_preset": "last_7d",
    },
    "ANALYTICS_SUMMARY": {},
}


# Expected command strings for each action_type. These are the contract — a
# CLI-syntax change in commands.py should land here in the same edit so the
# smoke test catches drift.
EXPECTED_COMMANDS: dict[str, str] = {
    "CREATE_PAUSED_META_CAMPAIGN": (
        "meta ads campaign create "
        "--name TB_PodcastShow_LEADS_20260512_v1 "
        "--objective OUTCOME_LEADS "
        "--daily-budget 2500 "
        "--output json --no-input --force"
    ),
    "CREATE_META_AD_SET_DRAFT": (
        "meta ads adset create meta_campaign_001 "
        "--name TB_PodcastShow_LEADS_20260512_v1_adset01 "
        "--optimization-goal OFFSITE_CONVERSIONS "
        "--billing-event IMPRESSIONS "
        "--bid-amount 500 "
        "--targeting-countries US "
        "--output json --no-input --force"
    ),
    "CREATE_META_AD_CREATIVE_DRAFT": (
        "meta ads creative create "
        "--name TB_PodcastShow_LEADS_20260512_creative01 "
        "--page-id page_placeholder "
        "--image /tmp/asset_v01.png "
        "--body 'New show drops Friday. Listen to the trailer.' "
        "--title 'New season drop' "
        "--link-url 'https://example.test/show1?utm_source=meta' "
        "--call-to-action LISTEN_NOW "
        "--output json --no-input --force"
    ),
    "CREATE_META_AD_DRAFT": (
        "meta ads ad create meta_adset_001 "
        "--name TB_PodcastShow_LEADS_20260512_ad01 "
        "--creative-id meta_creative_001 "
        "--output json --no-input --force"
    ),
    "EDIT_META_AD_DRAFT": (
        "meta ads ad update meta_ad_001 "
        "--creative-id meta_creative_002 "
        "--output json --no-input --force"
    ),
    "EDIT_META_AD_SET_BUDGET": (
        "meta ads adset update meta_adset_001 "
        "--daily-budget 3000 "
        "--output json --no-input --force"
    ),
    "DUPLICATE_META_AD": (
        "meta ads ad create meta_adset_001 "
        "--name TB_PodcastShow_LEADS_20260512_ad01_v2 "
        "--creative-id meta_creative_001 "
        "--output json --no-input --force"
    ),
    "LAUNCH_META_CAMPAIGN": (
        "meta ads campaign update meta_campaign_001 --status ACTIVE --output json --no-input --force\n"
        "meta ads adset update meta_adset_001 --status ACTIVE --output json --no-input --force\n"
        "meta ads ad update meta_ad_001 --status ACTIVE --output json --no-input --force"
    ),
    "PAUSE_META_CAMPAIGN": (
        "meta ads campaign update meta_campaign_001 --status PAUSED --output json --no-input --force"
    ),
    "PAUSE_META_AD": (
        "meta ads ad update meta_ad_001 --status PAUSED --output json --no-input --force"
    ),
    "EMERGENCY_PAUSE": (
        "meta ads ad update meta_ad_001 --status PAUSED --output json --no-input --force"
    ),
    "PULL_META_PERFORMANCE": (
        "meta ads insights get "
        "--campaign_id meta_campaign_001 "
        "--date-preset last_7d "
        "--fields spend,impressions,reach,clicks,ctr,cpc,actions,cost_per_action_type "
        "--output json --no-input --force"
    ),
    "ANALYTICS_SUMMARY": (
        "# ANALYTICS_SUMMARY — no CLI invocation; agent writes execution_result.notes only"
    ),
}


def _run_command_case(action_type: str) -> bool:
    payload = CANONICAL_PAYLOADS[action_type]
    expected = EXPECTED_COMMANDS[action_type]
    try:
        actual = build_command(action_type, payload)
    except CommandBuildError as e:
        print(f"BAD  build_command({action_type:30s}) raised: {e}")
        return False
    if actual == expected:
        print(f"OK   build_command({action_type})")
        return True
    print(f"BAD  build_command({action_type})")
    print(f"     expected: {expected!r}")
    print(f"     actual:   {actual!r}")
    return False


def _run_validate_naming_match_case() -> bool:
    # A canonical CREATE_PAUSED_META_CAMPAIGN command should match the
    # default D-012 pattern.
    cmd = build_command(
        "CREATE_PAUSED_META_CAMPAIGN",
        CANONICAL_PAYLOADS["CREATE_PAUSED_META_CAMPAIGN"],
    )
    ok = validate_command_naming(cmd, DEFAULT_CAMPAIGN_NAMING_PATTERN)
    if ok:
        print("OK   validate_command_naming(canonical CREATE_PAUSED) matches default pattern")
        return True
    print("BAD  validate_command_naming(canonical CREATE_PAUSED) failed default pattern")
    return False


def _run_validate_naming_mismatch_case() -> bool:
    # Build a deliberately bad name (lowercase) and confirm the validator
    # rejects.
    bad_payload = dict(CANONICAL_PAYLOADS["CREATE_PAUSED_META_CAMPAIGN"])
    bad_payload["campaign_name"] = "tb_podcastshow_leads_20260512_v1"  # ← lowercase
    cmd = build_command("CREATE_PAUSED_META_CAMPAIGN", bad_payload)
    ok = validate_command_naming(cmd, DEFAULT_CAMPAIGN_NAMING_PATTERN)
    if not ok:
        print("OK   validate_command_naming(lowercase name) correctly rejected")
        return True
    print("BAD  validate_command_naming(lowercase name) was NOT rejected")
    return False


def _run_validate_naming_no_name_flag_case() -> bool:
    # A LAUNCH command has no --name flag; validator should return True
    # (nothing to validate).
    cmd = build_command(
        "LAUNCH_META_CAMPAIGN",
        CANONICAL_PAYLOADS["LAUNCH_META_CAMPAIGN"],
    )
    ok = validate_command_naming(cmd, DEFAULT_CAMPAIGN_NAMING_PATTERN)
    if ok:
        print("OK   validate_command_naming(LAUNCH, no --name) returns True")
        return True
    print("BAD  validate_command_naming(LAUNCH, no --name) returned False")
    return False


def _run_unknown_action_type_case() -> bool:
    try:
        build_command("UNKNOWN_ACTION", {})
    except CommandBuildError:
        print("OK   build_command(UNKNOWN_ACTION) raised CommandBuildError")
        return True
    print("BAD  build_command(UNKNOWN_ACTION) did not raise")
    return False


def _run_missing_payload_keys_case() -> bool:
    try:
        build_command("CREATE_PAUSED_META_CAMPAIGN", {"campaign_name": "X"})  # missing keys
    except CommandBuildError:
        print("OK   build_command(missing keys) raised CommandBuildError")
        return True
    print("BAD  build_command(missing keys) did not raise")
    return False


def main() -> int:
    # Round-trip every action_type.
    cmd_results = [_run_command_case(at) for at in sorted(EXPECTED_COMMANDS.keys())]
    # validate_command_naming surface.
    naming_results = [
        _run_validate_naming_match_case(),
        _run_validate_naming_mismatch_case(),
        _run_validate_naming_no_name_flag_case(),
    ]
    # Defensive cases.
    defensive_results = [
        _run_unknown_action_type_case(),
        _run_missing_payload_keys_case(),
    ]
    results = cmd_results + naming_results + defensive_results
    passed = sum(1 for r in results if r)
    total = len(results)
    print(f"\n{passed}/{total} cases passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
