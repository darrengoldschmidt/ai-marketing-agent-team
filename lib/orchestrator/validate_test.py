"""
Smoke test for lib/orchestrator/validate.py.

Runs one round per schema in schemas/. Each round runs (a) a clean fixture
and (b) a deliberately-bad fixture that exercises the schema's most
load-bearing conditional invariant. Pass/fail per round; exit 0 only if
all rounds pass.

Coverage as of 2026-05-12 session 9:
    CampaignBrief            — clean + missing-required/bad-enum/extra-root-key
    AdsPlumbingReport        — clean + launch=>build invariant violated (D-017)
    ResearchAndPositioning   — clean + VOC non-assumption missing source (D-018)
    CreativeBrief            — clean + matrix on, variant missing matrixCoords (D-019)
    MetaCampaignPlan         — clean + budgetMode=daily but dailyBudgetCents missing
    ComplianceLintResult     — clean + passed=true with severity='block' rule (D-020)
    ReviewReport             — clean (pre_launch, approved) + pre_launch missing meta_campaign_plan_id
    ApprovalCard             — clean (build) + action_type=LAUNCH but launchEligible=false (D-006/D-012)
    ApprovalDecision         — clean (approved/build) + decision='edit' but edited_payload missing
    ExecutionResult          — clean (ok dry-run) + status='ok' but exit_code=4 (status/exit coherence)
    ProducedAssets           — clean (single image, no matrix) + asset_type=voiceover missing voiceover_script (D-019)
    PerformanceReport        — clean (daily pull) + per_ad_metrics entry missing hook_id (D-021)
    AnalyticsReport          — clean (summary, not in lockout) + in_lockout=true with EDIT_META_AD_SET_BUDGET recommendation (D-012)
    CreativeLearning         — clean (3-sample winner) + surfaced entry with sample_size=2 (D-021 floor violated)

Run via:
    python -m lib.orchestrator.validate_test
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .validate import validate, load_schema


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
SCHEMA_DIR = PROJECT_ROOT / "schemas"


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures — placeholder data only (D-024). No real client identifiers.
# ─────────────────────────────────────────────────────────────────────────────

CAMPAIGN_BRIEF_VALID: dict = {
    "business_id": "test_business_001",
    "campaignBrief": {
        "campaignName": "Lead Magnet Test",
        "campaignGoal": "Generate low-cost email leads for the free worksheet.",
        "primaryObjective": "Lead generation",
        "funnelType": "Meta ad -> landing page -> opt-in -> nurture",
        "offerToPromote": "Free downloadable starter worksheet",
        "targetAudienceSummary": "Adults who repeatedly start and abandon habit systems.",
        "mainPainPoint": "Repeatedly starting and stopping habit systems.",
        "mainDesire": "A small, doable next step.",
        "primaryAngle": "The next step does not have to be big.",
        "secondaryAngles": [
            "Consistency comes from a small system, not from willpower.",
            "Restarting is normal; the worksheet is for restarters.",
        ],
        "recommendedMetaObjective": "Leads if a lead form is used; Traffic otherwise.",
        "recommendedBudgetRange": "$5-$15/day",
        "recommendedTestDuration": "3 days workflow / 7-14 days performance",
        "successMetrics": [
            "Cost per lead",
            "Landing page conversion rate",
        ],
        "requiredAssets": ["Landing page", "Ad copy variants", "Static image"],
        "knownRisks": ["Compliance: avoid medical claims"],
        "missingInformation": ["No proof points provided"],
        "includeMarketControl": True,
        "nextAgentsToRun": ["ads-plumbing", "research-and-positioning"],
    },
}


CAMPAIGN_BRIEF_BAD: dict = {
    "business_id": "test_business_001",
    "campaignBrief": {
        # Missing required: campaignName, campaignGoal, etc.
        "secondaryAngles": ["only one — but schema requires at least 2"],
        # nextAgentsToRun uses an invalid slug (not in enum)
        "nextAgentsToRun": ["Research and Positioning Agent"],
    },
    "unexpectedRoot": "this top-level extra key violates additionalProperties=false",
}


ADS_PLUMBING_VALID: dict = {
    "business_id": "test_business_003",
    "adsPlumbingReport": {
        "overallStatus": "ready",
        "launchEligible": True,
        "buildEligible": True,
        "blockingIssues": [],
        "warnings": ["Domain verification expires in 30 days"],
        "verifiedAssets": {
            "adAccountId": "act_placeholder",
            "businessManagerId": "bm_placeholder",
            "pageId": "page_placeholder",
            "instagramAccountId": "ig_placeholder",
            "pixelId": "pixel_placeholder",
            "datasetId": "dataset_placeholder",
            "domainVerified": True,
            "conversionEventSelected": "Lead",
        },
        "trackingReadiness": {
            "pixelStatus": "green",
            "capiStatus": "green",
            "deduplicationStatus": "green",
            "eventMatchQuality": "good",
            "dryRunRequired": True,
            "dryRunWindowHours": 48,
            "dryRunPassed": True,
            "variancePercent": 4.2,
        },
        "permissionReadiness": {
            "systemUserTokenVerified": True,
            "requiredPermissionsPresent": [
                "ads_management",
                "ads_read",
                "pages_manage_ads",
                "business_management",
                "pages_read_engagement",
            ],
            "missingPermissions": [],
        },
        "landingPageReadiness": {
            "urlReachable": True,
            "utmSupport": True,
            "conversionPathKnown": True,
            "notes": ["Form posts to internal endpoint; conversion fires on success page"],
        },
        "requiredFixesBeforeLaunch": [],
        "recommendedFixesBeforeBuild": [],
        "handoff": {
            "canProceedToResearch": True,
            "canProceedToCampaignBuild": True,
            "canProceedToLaunch": True,
            "reasoning": "All readiness checks green; CAPI dry-run within tolerance.",
        },
    },
}


ADS_PLUMBING_BAD_INVARIANT: dict = {
    # Violates the if/then invariant: launchEligible=true must imply buildEligible=true.
    "business_id": "test_business_003",
    "adsPlumbingReport": {
        "overallStatus": "ready",
        "launchEligible": True,
        "buildEligible": False,  # ← contradicts launchEligible=true
        "blockingIssues": [],
        "warnings": [],
        "verifiedAssets": {
            "adAccountId": "",
            "businessManagerId": "",
            "pageId": "",
            "instagramAccountId": "",
            "pixelId": "",
            "datasetId": "",
            "domainVerified": True,
            "conversionEventSelected": "Lead",
        },
        "trackingReadiness": {
            "pixelStatus": "green",
            "capiStatus": "green",
            "deduplicationStatus": "green",
            "eventMatchQuality": "good",
            "dryRunRequired": True,
            "dryRunWindowHours": 48,
            "dryRunPassed": True,
            "variancePercent": 4.2,
        },
        "permissionReadiness": {
            "systemUserTokenVerified": True,
            "requiredPermissionsPresent": [],
            "missingPermissions": [],
        },
        "landingPageReadiness": {
            "urlReachable": True,
            "utmSupport": True,
            "conversionPathKnown": True,
            "notes": [],
        },
        "requiredFixesBeforeLaunch": [],
        "recommendedFixesBeforeBuild": [],
        "handoff": {
            "canProceedToResearch": True,
            "canProceedToCampaignBuild": False,
            "canProceedToLaunch": True,
            "reasoning": "Test fixture; deliberately violates the launch=>build invariant.",
        },
    },
}


RESEARCH_VALID: dict = {
    "business_id": "test_business_002",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000000",
    "researchAndPositioning": {
        "audienceExcavation": {
            "customerSegments": [
                {
                    "segmentName": "Lapsed habit-tracker users",
                    "description": "Adults who tried 2+ habit systems and quit.",
                }
            ],
            "antiCustomerProfile": {
                "description": "Heavy quantified-self enthusiasts who already track 20 habits daily — they do not need a starter worksheet.",
                "disqualifyingTraits": ["already tracks 5+ habits", "uses an Apple Watch ring religiously"],
                "reasoning": "They are over-served and will convert on novelty, not on a lead magnet.",
            },
            "voiceOfCustomerQuotes": [
                {
                    "vocId": "voc-001",
                    "text": "I keep starting and stopping. I think the problem is me.",
                    "source_url_or_file": "operator_personal_knowledge_2026-04-15",
                    "is_assumption": False,
                }
            ],
            "painPoints": ["Self-trust erosion"],
            "desires": ["A small win"],
            "objections": ["I have tried planners before"],
            "buyingTriggers": ["Public commitment moment"],
            "wrongFitClickRisks": ["Optimizers who already track everything"],
            "emotionalDrivers": ["Shame about past failure"],
            "practicalDrivers": ["Quick to download"],
            "customerLanguage": ["restart again", "another planner"],
            "assumptions": ["Operator hypothesis: shame is the dominant emotion"],
        },
        "hookEngineering": {
            "hookLibrary": [
                {
                    "hookId": "hook-001",
                    "hookText": "You may not need more motivation. You may need a smaller first step.",
                    "awarenessStage": "problem_aware",
                    "sourceVOCIds": ["voc-001"],
                    "specificityScore": 7,
                    "aiTellsRisk": "low",
                    "complianceRisk": "low",
                    "targetingSignalDensity": 2,
                },
                {
                    "hookId": "hook-002",
                    "hookText": "Restarting is normal. The worksheet is for restarters.",
                    "awarenessStage": "problem_aware",
                    "sourceVOCIds": ["voc-001"],
                    "specificityScore": 6,
                    "aiTellsRisk": "low",
                    "complianceRisk": "low",
                    "targetingSignalDensity": 2,
                },
                {
                    "hookId": "hook-003",
                    "hookText": "Two pages. One next step. No willpower required.",
                    "awarenessStage": "solution_aware",
                    "sourceVOCIds": [],
                    "specificityScore": 8,
                    "aiTellsRisk": "low",
                    "complianceRisk": "low",
                    "targetingSignalDensity": 1,
                },
            ],
        },
        "intentFilterDesign": {
            "primaryIntentFilter": {
                "intentFilterId": "intent-001",
                "openingLine": "Have you started and stopped 3+ habit systems this year?",
                "filterAxis": "behavior",
                "repulsionStrength": 0.88,
                "qualificationStrength": 0.72,
                "complianceSafeGrammar": True,
                "rationale": "Targets repeat-restarter behavior with conditional grammar.",
            },
            "filterAxesRanked": [
                "situation_or_event",
                "behavior",
                "awareness_stage",
            ],
        },
        "positioningStatement": "For adults who keep restarting habit systems, the worksheet is the smallest viable next step.",
        "mainPromise": "One small action you can start today.",
        "supportingProofPoints": [],
        "messagePillars": ["Smaller first steps", "Self-trust restoration"],
        "anglesToTest": ["Problem reframe", "Restarter identity"],
        "anglesToAvoid": ["Optimization-as-identity"],
        "recommendedCTA": "Download the free worksheet",
        "notesForCopywriter": "Lean problem-aware; do not assume product knowledge.",
    },
    "nextAgentsToRun": ["creative-and-copy"],
}


CREATIVE_BRIEF_VALID_NO_MATRIX: dict = {
    "business_id": "test_business_004",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000000",
    "creativeBrief": {
        "creativeStrategy": "Lead with seasonal-urgency hook; the share-window itself is the qualifier.",
        "approvedHookIds": ["00000000-0000-0000-0000-000000000aaa"],
        "intentFilterIds": ["00000000-0000-0000-0000-000000000bbb"],
        "variantPlan": [
            {
                "variantId": "v01_season_open",
                "hookId": "00000000-0000-0000-0000-000000000aaa",
                "intentFilterId": "00000000-0000-0000-0000-000000000bbb",
                "format": "static_image",
                "aspectRatios": ["1:1", "4:5"],
                "copy": {
                    "primaryText": "Weekly share window opens next month. Limited number of subscriptions.",
                    "headline": "Reserve your weekly share",
                    "cta": "Sign Up",
                },
                "visualSpec": {
                    "imageOrVideoDescription": "Tabletop scene of seasonal vegetables in a wood crate, natural light.",
                    "designNotes": "Warm, earthy color palette. Minimal text overlay.",
                    "avoid": ["stock-photo families", "lifestyle clichés"],
                },
            }
        ],
        "backendRouting": {
            "image": "flux2_pro",
            "video": "",
            "voiceover": "",
        },
        "complianceNotes": [],
        "brandNotes": {},
        "matrixTestId": None,
        "status": "draft",
    },
    "nextAgentsToRun": [],
}


CREATIVE_BRIEF_MATRIX_ON_MISSING_COORDS: dict = {
    # matrixTestId is set, but variantPlan entries omit matrixCoords — violates D-019.
    "business_id": "test_business_004",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000000",
    "creativeBrief": {
        "creativeStrategy": "x",
        "approvedHookIds": ["00000000-0000-0000-0000-000000000aaa"],
        "intentFilterIds": ["00000000-0000-0000-0000-000000000bbb"],
        "variantPlan": [
            {
                "variantId": "v01",
                "hookId": "00000000-0000-0000-0000-000000000aaa",
                "intentFilterId": "00000000-0000-0000-0000-000000000bbb",
                "format": "static_image",
                "aspectRatios": ["1:1"],
                "copy": {
                    "primaryText": "x",
                    "headline": "x",
                    "cta": "Sign Up",
                },
                "visualSpec": {
                    "imageOrVideoDescription": "x",
                    "designNotes": "x",
                    "avoid": ["x"],
                },
                # Missing matrixCoords — bad given matrixTestId below.
            }
        ],
        "backendRouting": {"image": "flux2_pro", "video": "", "voiceover": ""},
        "complianceNotes": [],
        "brandNotes": {},
        "matrixTestId": "00000000-0000-0000-0000-000000000ccc",
        "status": "draft",
    },
}


META_CAMPAIGN_PLAN_VALID: dict = {
    # Daily-budget plan with one ad set + one ad. Single variant, no matrix.
    # Exercises the AdSpec D-021 telemetry key set and the daily-budget branch
    # of the budget-mode invariant (dailyBudgetCents present, lifetimeBudgetCents null).
    "business_id": "test_business_005",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "brief_id": "00000000-0000-0000-0000-000000000bbb",
    "metaCampaignPlan": {
        "campaign": {
            "name": "TB005|leads|meetingnotes|spring|v01",
            "objective": "OUTCOME_LEADS",
            "specialAdCategory": "NONE",
            "budgetMode": "daily",
            "dailyBudgetCents": 1500,
            "lifetimeBudgetCents": None,
            "startTime": "2026-05-15T00:00:00Z",
            "endTime": None,
            "bidStrategy": "LOWEST_COST_WITHOUT_CAP",
        },
        "adSets": [
            {
                "name": "TB005|leads|meetingnotes|spring|adset01",
                "optimizationEvent": "Lead",
                "targeting": {
                    "geo_locations": {"countries": ["US"]},
                    "age_min": 28,
                    "age_max": 55,
                },
                "placements": {"automatic": True},
                "scheduledStart": None,
                "scheduledEnd": None,
                "dailyBudgetCents": None,
                "lifetimeBudgetCents": None,
                "bidAmountCents": None,
                "attributionWindow": "7d_click_1d_view",
                "billingEvent": "IMPRESSIONS",
            }
        ],
        "ads": [
            {
                "adName": "TB005|leads|meetingnotes|spring|adset01|v01",
                "adConceptId": "00000000-0000-0000-0000-000000000ccc",
                "variantId": "v01_problem_reframe",
                "hookId": "00000000-0000-0000-0000-000000000ddd",
                "intentFilterId": "00000000-0000-0000-0000-000000000eee",
                "matrixCoords": None,
                "adSetIndex": 0,
                "creative": {
                    "creativeId": None,
                    "producedAssetRefs": [],
                    "primaryText": "Meeting notes that turn themselves into action items.",
                    "headline": "Stop rewriting your notes",
                    "link": "https://example.test/landing?utm_source=meta&utm_campaign=spring",
                },
                "ctaType": "SIGN_UP",
                "trackingSpecs": {"action.type": "offsite_conversion", "fb_pixel": ["pixel_placeholder"]},
            }
        ],
        "tracking": {
            "pixelId": "pixel_placeholder",
            "capiDatasetId": "dataset_placeholder",
            "conversionEvent": "Lead",
            "attributionSetting": "7d_click_1d_view",
        },
        "budgetGuardrails": {
            "dailySpendCap": 25.00,
            "maxCpa": 50.00,
            "minRoas": None,
            "namingPatternOverrides": {},
        },
        "status": "planned",
        "idempotencyKey": None,
    },
    "nextAgentsToRun": ["review"],
}


META_CAMPAIGN_PLAN_BAD_BUDGET_INVARIANT: dict = {
    # Violates the daily-budget invariant: budgetMode='daily' but dailyBudgetCents
    # is missing AND lifetimeBudgetCents is set instead. The if/then in $defs/Campaign
    # should catch this (then.required:["dailyBudgetCents"] + then.properties
    # forces lifetimeBudgetCents to null).
    "business_id": "test_business_005",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "brief_id": "00000000-0000-0000-0000-000000000bbb",
    "metaCampaignPlan": {
        "campaign": {
            "name": "TB005|leads|meetingnotes|spring|v01",
            "objective": "OUTCOME_LEADS",
            "specialAdCategory": "NONE",
            "budgetMode": "daily",
            # Missing dailyBudgetCents — bad.
            "lifetimeBudgetCents": 50000,
            "startTime": "2026-05-15T00:00:00Z",
            "endTime": None,
            "bidStrategy": "LOWEST_COST_WITHOUT_CAP",
        },
        "adSets": [
            {
                "name": "TB005|leads|meetingnotes|spring|adset01",
                "optimizationEvent": "Lead",
                "targeting": {},
                "placements": {"automatic": True},
                "attributionWindow": "7d_click_1d_view",
                "billingEvent": "IMPRESSIONS",
            }
        ],
        "ads": [
            {
                "adName": "TB005|leads|meetingnotes|spring|adset01|v01",
                "adConceptId": "00000000-0000-0000-0000-000000000ccc",
                "variantId": "v01_problem_reframe",
                "hookId": "00000000-0000-0000-0000-000000000ddd",
                "intentFilterId": "00000000-0000-0000-0000-000000000eee",
                "matrixCoords": None,
                "adSetIndex": 0,
                "creative": {
                    "link": "https://example.test/landing",
                },
                "ctaType": "SIGN_UP",
                "trackingSpecs": {},
            }
        ],
        "tracking": {
            "pixelId": "pixel_placeholder",
            "capiDatasetId": "dataset_placeholder",
            "conversionEvent": "Lead",
            "attributionSetting": "7d_click_1d_view",
        },
        "budgetGuardrails": {
            "dailySpendCap": 25.00,
            "maxCpa": 50.00,
            "minRoas": None,
        },
        "status": "planned",
        "idempotencyKey": None,
    },
}


COMPLIANCE_LINT_VALID: dict = {
    "business_id": "test_business_006",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "brief_id": None,
    "variant_id": None,
    "asset_id": None,
    "concept_id": "00000000-0000-0000-0000-00000000c001",
    "complianceLintResult": {
        "passed": True,
        "rule_pack_version": "1.0.0",
        "failed_rules": [],
        "warnings": [
            {
                "rule_id": "hype_language.world_first",
                "pack_id": "hype_language",
                "matched_text": "world's first",
                "suggested_fix": "Rephrase without the superlative",
            }
        ],
        "lint_input_text_hash": "a" * 64,
        "notes": "clean run; one warning surfaced from hype_language pack",
    },
}


COMPLIANCE_LINT_BAD_PASSED_WITH_BLOCK: dict = {
    # passed=true but failed_rules contains a severity='block' entry — violates the
    # if/then branch that restricts failed_rules items' severity to ['warn'] when passed=true.
    "business_id": "test_business_006",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "brief_id": None,
    "variant_id": None,
    "asset_id": None,
    "concept_id": "00000000-0000-0000-0000-00000000c001",
    "complianceLintResult": {
        "passed": True,
        "rule_pack_version": "1.0.0",
        "failed_rules": [
            {
                "rule_id": "medical_claims.cure",
                "pack_id": "medical_claims",
                "matched_text": "cures anxiety",
                "severity": "block",
                "suggested_fix": "Remove medical claim",
            }
        ],
        "warnings": [],
        "lint_input_text_hash": "b" * 64,
    },
}


REVIEW_REPORT_VALID_PRE_LAUNCH: dict = {
    "business_id": "test_business_006",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "reviewReport": {
        "mode": "pre_launch",
        "meta_campaign_plan_id": "00000000-0000-0000-0000-000000000bbb",
        "performance_report_id": None,
        "compliance_lint_result_ids": [
            "00000000-0000-0000-0000-00000000d001",
            "00000000-0000-0000-0000-00000000d002",
        ],
        "result": "approved",
        "findings": [],
        "rationale": "Both variants align with brand voice; no blocker findings; lint pre-gate clean.",
        "status": "draft",
        "telemetry": {
            "brief_id": "00000000-0000-0000-0000-000000000ccc",
            "variant_ids": ["v01_a", "v02_b"],
            "hook_ids": ["11111111-1111-1111-1111-111111111aaa"],
            "intent_filter_ids": ["22222222-2222-2222-2222-222222222aaa"],
            "matrix_test_id": None,
        },
    },
    "nextAgentsToRun": ["approval-and-execution"],
}


APPROVAL_CARD_VALID_BUILD: dict = {
    # Build-class card for a CREATE_PAUSED_META_CAMPAIGN action. plumbing_status
    # carries buildEligible=true; launchEligible can be false here because build
    # cards do not require launch-eligibility (paused-resource creation is
    # harmless even when launch is blocked upstream).
    "business_id": "test_business_007",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "approvalCard": {
        "action_id": "00000000-0000-0000-0000-00000000a001",
        "action_type": "CREATE_PAUSED_META_CAMPAIGN",
        "approval_class": "build",
        "budget_direction": "na",
        "cli_command_preview": "meta ads campaign create --name 'TB007|leads|show1|spring|v01' --objective OUTCOME_LEADS --daily-budget 2500 --output json --no-input --force",
        "expires_at": "2026-05-13T12:00:00Z",
        "summary": "Create one paused Meta lead generation campaign with one ad set and two ad variants. No spend until Launch approval.",
        "affected_resources": {
            "meta_campaign_plan_id": "00000000-0000-0000-0000-00000000b001",
            "ads": [
                {
                    "adConceptId": "00000000-0000-0000-0000-00000000c001",
                    "variantId": "v01_show_launch",
                    "primaryText": "New show drops Friday. Listen to the trailer.",
                    "headline": "New season drop",
                    "description": "Regional indie podcast network",
                    "cta": "Listen Now",
                    "link": "https://example.test/show1?utm_source=meta&utm_campaign=spring",
                    "creativePreviewUrl": None,
                }
            ],
        },
        "thresholds_snapshot": {
            "daily_spend_cap": 30.00,
            "max_cpa": 25.00,
            "min_roas": None,
            "naming_pattern_overrides": {},
        },
        "plumbing_status": {
            "buildEligible": True,
            "launchEligible": False,
            "capi_green": True,
            "report_id": "00000000-0000-0000-0000-00000000p001",
        },
        "signed_approve_url": "https://approval.example.test/decide?action_id=00000000-0000-0000-0000-00000000a001&decision=approved&nonce=n1&sig=abc",
        "signed_reject_url": "https://approval.example.test/decide?action_id=00000000-0000-0000-0000-00000000a001&decision=rejected&nonce=n1&sig=def",
        "signed_edit_url": "https://approval.example.test/edit?action_id=00000000-0000-0000-0000-00000000a001&nonce=n1&sig=ghi",
        "nonce": "n1",
        "hmac_signature": "abc",
    },
}


APPROVAL_CARD_BAD_LAUNCH_PLUMBING_NOT_ELIGIBLE: dict = {
    # action_type='LAUNCH_META_CAMPAIGN' triggers the if/then requiring
    # plumbing_status.launchEligible=true. This fixture sets launchEligible=false
    # — should trip the schema's const=true check.
    "business_id": "test_business_007",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "approvalCard": {
        "action_id": "00000000-0000-0000-0000-00000000a002",
        "action_type": "LAUNCH_META_CAMPAIGN",
        "approval_class": "launch",
        "budget_direction": "na",
        "cli_command_preview": "meta ads campaign update <CAMPAIGN_ID> --status ACTIVE --output json --no-input --force",
        "expires_at": "2026-05-12T13:00:00Z",
        "summary": "Launch (flip ACTIVE) the paused campaign created earlier. WILL SPEND MONEY at $25/day.",
        "affected_resources": {
            "meta_campaign_plan_id": "00000000-0000-0000-0000-00000000b001",
            "ads": [],
        },
        "thresholds_snapshot": {
            "daily_spend_cap": 30.00,
            "max_cpa": 25.00,
            "min_roas": None,
            "naming_pattern_overrides": {},
        },
        "plumbing_status": {
            "buildEligible": True,
            "launchEligible": False,  # ← bad: schema requires true for LAUNCH actions
            "capi_green": False,
            "report_id": "00000000-0000-0000-0000-00000000p001",
        },
        "signed_approve_url": "https://approval.example.test/decide?action_id=00000000-0000-0000-0000-00000000a002&decision=approved&nonce=n2&sig=abc",
        "signed_reject_url": "https://approval.example.test/decide?action_id=00000000-0000-0000-0000-00000000a002&decision=rejected&nonce=n2&sig=def",
        "signed_edit_url": "https://approval.example.test/edit?action_id=00000000-0000-0000-0000-00000000a002&nonce=n2&sig=ghi",
        "nonce": "n2",
        "hmac_signature": "abc",
    },
}


APPROVAL_DECISION_VALID_APPROVED_BUILD: dict = {
    # Operator clicked approve on a build card. Single-approval path — secondary
    # is not required.
    "business_id": "test_business_007",
    "action_id": "00000000-0000-0000-0000-00000000a001",
    "approvalDecision": {
        "decision": "approved",
        "decided_at": "2026-05-12T13:15:00Z",
        "decision_reason": None,
        "approval_class": "build",
        "edited_payload": None,
        "secondary": {
            "required": False,
            "decided_at": None,
            "decided_by": None,
        },
        "nonce": "n1",
        "notes": "click landed 23h before expiry; HMAC verified; primary approval; build class so no second click required",
    },
}


APPROVAL_DECISION_BAD_EDIT_MISSING_PAYLOAD: dict = {
    # decision='edit' triggers the if/then requiring edited_payload. This
    # fixture omits edited_payload — should trip the schema's required violation.
    "business_id": "test_business_007",
    "action_id": "00000000-0000-0000-0000-00000000a001",
    "approvalDecision": {
        "decision": "edit",
        "decided_at": "2026-05-12T13:15:00Z",
        "decision_reason": "Operator wants to drop daily budget from $25 to $15",
        "approval_class": "build",
        # Missing edited_payload — bad given decision='edit'
        "secondary": {
            "required": False,
            "decided_at": None,
            "decided_by": None,
        },
        "nonce": "n1",
    },
}


EXECUTION_RESULT_VALID_OK_DRY_RUN: dict = {
    # Successful dry-run for a build action. status='ok', exit_code=0, stderr empty,
    # meta_resource_ids empty (dry-run never creates Meta-side resources).
    "business_id": "test_business_007",
    "action_id": "00000000-0000-0000-0000-00000000a001",
    "executionResult": {
        "cli_invocation_id": "00000000-0000-0000-0000-00000000i001",
        "executed_at": "2026-05-12T13:16:00Z",
        "dry_run": True,
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "meta_resource_ids": {
            "campaign_id": None,
            "ad_set_id": None,
            "ad_id": None,
            "creative_id": None,
            "additional_ids": {},
        },
        "status": "ok",
        "failure_kind": None,
        "duration_ms": None,
        "notes": "Phase 4 dry-run; CLI command captured in approval_actions.cli_command_preview; no shell process spawned",
    },
}


EXECUTION_RESULT_BAD_OK_BUT_EXIT_NONZERO: dict = {
    # status='ok' triggers the if/then requiring exit_code=0 AND stderr="". This
    # fixture sets exit_code=4 while claiming status='ok' — incoherent; should
    # trip the schema's const=0 check on exit_code.
    "business_id": "test_business_007",
    "action_id": "00000000-0000-0000-0000-00000000a001",
    "executionResult": {
        "cli_invocation_id": "00000000-0000-0000-0000-00000000i002",
        "executed_at": "2026-05-12T13:16:00Z",
        "dry_run": False,
        "exit_code": 4,  # ← bad: status='ok' implies exit_code=0
        "stdout": "",
        "stderr": "",
        "meta_resource_ids": {
            "campaign_id": None,
            "ad_set_id": None,
            "ad_id": None,
            "creative_id": None,
            "additional_ids": {},
        },
        "status": "ok",
        "failure_kind": None,
        "duration_ms": 12500,
        "notes": "deliberately incoherent fixture",
    },
}


REVIEW_REPORT_BAD_PRE_LAUNCH_MISSING_PLAN_ID: dict = {
    # mode='pre_launch' but meta_campaign_plan_id is omitted — violates the if/then that
    # requires meta_campaign_plan_id and forbids performance_report_id for pre_launch.
    "business_id": "test_business_006",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "reviewReport": {
        "mode": "pre_launch",
        # Missing meta_campaign_plan_id — bad.
        "performance_report_id": None,
        "compliance_lint_result_ids": [],
        "result": "approved",
        "findings": [],
        "rationale": "x",
        "status": "draft",
        "telemetry": {
            "brief_id": None,
            "variant_ids": [],
            "hook_ids": [],
            "intent_filter_ids": [],
            "matrix_test_id": None,
        },
    },
}


RESEARCH_BAD_VOC: dict = {
    # VOC quote claims is_assumption=false but omits source_url_or_file.
    # Should trigger the if/then in $defs/VoiceOfCustomerQuote.
    "business_id": "test_business_002",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000000",
    "researchAndPositioning": {
        "audienceExcavation": {
            "customerSegments": [
                {"segmentName": "Lapsed habit-tracker users", "description": "x"}
            ],
            "antiCustomerProfile": {
                "description": "x",
                "disqualifyingTraits": ["x"],
                "reasoning": "x",
            },
            "voiceOfCustomerQuotes": [
                {
                    "vocId": "voc-001",
                    "text": "I keep starting and stopping.",
                    "is_assumption": False,
                    # Missing source_url_or_file — bad per D-018.
                }
            ],
            "painPoints": [],
            "desires": [],
            "objections": [],
            "buyingTriggers": [],
            "wrongFitClickRisks": [],
            "emotionalDrivers": [],
            "practicalDrivers": [],
            "customerLanguage": [],
            "assumptions": [],
        },
        "hookEngineering": {
            "hookLibrary": [
                {
                    "hookId": "hook-001",
                    "hookText": "x",
                    "awarenessStage": "problem_aware",
                    "sourceVOCIds": [],
                    "specificityScore": 5,
                    "aiTellsRisk": "low",
                    "complianceRisk": "low",
                    "targetingSignalDensity": 1,
                },
                {
                    "hookId": "hook-002",
                    "hookText": "y",
                    "awarenessStage": "problem_aware",
                    "sourceVOCIds": [],
                    "specificityScore": 5,
                    "aiTellsRisk": "low",
                    "complianceRisk": "low",
                    "targetingSignalDensity": 1,
                },
                {
                    "hookId": "hook-003",
                    "hookText": "z",
                    "awarenessStage": "problem_aware",
                    "sourceVOCIds": [],
                    "specificityScore": 5,
                    "aiTellsRisk": "low",
                    "complianceRisk": "low",
                    "targetingSignalDensity": 1,
                },
            ],
        },
        "intentFilterDesign": {
            "primaryIntentFilter": {
                "intentFilterId": "intent-001",
                "openingLine": "x",
                "filterAxis": "behavior",
                "repulsionStrength": 0.5,
                "qualificationStrength": 0.5,
                "complianceSafeGrammar": True,
                "rationale": "x",
            },
            "filterAxesRanked": ["behavior"],
        },
        "positioningStatement": "x",
        "mainPromise": "x",
        "supportingProofPoints": [],
        "messagePillars": ["x"],
        "anglesToTest": ["x"],
        "anglesToAvoid": [],
        "recommendedCTA": "x",
        "notesForCopywriter": "",
    },
}


PRODUCED_ASSETS_VALID: dict = {
    # Single image asset, no matrix; D-021 telemetry keys present.
    "business_id": "test_business_004",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "brief_id": "00000000-0000-0000-0000-000000000bbb",
    "producedAssets": [
        {
            "asset_id": "00000000-0000-0000-0000-00000000aa01",
            "variant_id": "v01_season_open",
            "hook_id": "00000000-0000-0000-0000-000000000ddd",
            "intent_filter_id": "00000000-0000-0000-0000-000000000eee",
            "matrix_coords": None,
            "asset_type": "image",
            "backend": "flux2_pro",
            "prompt": "Tabletop scene of seasonal vegetables, natural light",
            "seed": "42",
            "aspect_ratio": "1:1",
            "regeneration_count": 0,
            "storage_url": "https://storage.example.test/marketing_creative_assets/aa01.png",
            "ocr_text": "",
            "voiceover_script": None,
            "duration_seconds": None,
            "brand_check_passed": True,
            "nsfw_check_passed": True,
            "notes": "first-pass render",
        }
    ],
    "nextAgentsToRun": ["meta-campaign"],
}


PRODUCED_ASSETS_BAD_VOICEOVER_MISSING_SCRIPT: dict = {
    # asset_type='voiceover' triggers the if/then requiring voiceover_script + duration_seconds.
    # This fixture leaves voiceover_script null and duration_seconds null — should trip the
    # then-branch's required constraint plus the type/minLength enforcement.
    "business_id": "test_business_004",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "brief_id": "00000000-0000-0000-0000-000000000bbb",
    "producedAssets": [
        {
            "asset_id": "00000000-0000-0000-0000-00000000aa02",
            "variant_id": "v01_season_open",
            "hook_id": "00000000-0000-0000-0000-000000000ddd",
            "intent_filter_id": "00000000-0000-0000-0000-000000000eee",
            "matrix_coords": None,
            "asset_type": "voiceover",
            "backend": "elevenlabs_multilingual_v2",
            "prompt": "",
            "seed": None,
            "aspect_ratio": None,
            "regeneration_count": 0,
            "storage_url": "https://storage.example.test/marketing_creative_assets/aa02.mp3",
            "ocr_text": None,
            "voiceover_script": None,  # ← bad: voiceover requires non-null script
            "duration_seconds": None,  # ← bad: voiceover requires duration
        }
    ],
}


PERFORMANCE_REPORT_VALID: dict = {
    # Scheduled-daily pull. Two ads in per_ad_metrics, each carrying D-021 telemetry keys.
    "business_id": "test_business_007",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "meta_campaign_plan_id": "00000000-0000-0000-0000-00000000b001",
    "brief_id": "00000000-0000-0000-0000-000000000bbb",
    "performanceReport": {
        "pulled_at": "2026-05-13T07:00:00Z",
        "window_start": "2026-05-06T00:00:00Z",
        "window_end": "2026-05-13T00:00:00Z",
        "date_preset": "last_7d",
        "trigger_reason": "scheduled_daily",
        "raw_insights_json": {"data": []},
        "per_ad_metrics": [
            {
                "ad_id": "meta_ad_001",
                "ad_concept_id": "00000000-0000-0000-0000-00000000c001",
                "variant_id": "v01_show_launch",
                "hook_id": "11111111-1111-1111-1111-111111111aaa",
                "intent_filter_id": "22222222-2222-2222-2222-222222222aaa",
                "matrix_coords": None,
                "spend": 87.50,
                "impressions": 12400,
                "clicks": 312,
                "conversions": 18,
                "cost_per_action": 4.86,
                "ctr": 0.0252,
                "cpm": 7.06,
                "roas": None,
            },
            {
                "ad_id": "meta_ad_002",
                "ad_concept_id": "00000000-0000-0000-0000-00000000c002",
                "variant_id": "v02_show_launch",
                "hook_id": "11111111-1111-1111-1111-111111111bbb",
                "intent_filter_id": "22222222-2222-2222-2222-222222222aaa",
                "matrix_coords": None,
                "spend": 87.50,
                "impressions": 14100,
                "clicks": 198,
                "conversions": 6,
                "cost_per_action": 14.58,
                "ctr": 0.0140,
                "cpm": 6.21,
                "roas": None,
            },
        ],
        "per_adset_metrics": [
            {
                "ad_set_id": "meta_adset_001",
                "spend": 175.00,
                "impressions": 26500,
                "clicks": 510,
                "conversions": 24,
            }
        ],
        "per_campaign_metrics": {
            "spend": 175.00,
            "impressions": 26500,
            "clicks": 510,
            "conversions": 24,
            "ctr": 0.0192,
            "cpm": 6.60,
            "cpa": 7.29,
            "roas": None,
        },
        "action_id": "00000000-0000-0000-0000-00000000a999",
        "notes": "scheduled daily pull; both variants in EDIT_LOCKOUT window (campaign age 3d).",
    },
}


PERFORMANCE_REPORT_BAD_AD_MISSING_HOOK_ID: dict = {
    # per_ad_metrics[0] omits hook_id — violates D-021 telemetry-keys-mandatory invariant on
    # PerAdMetric.required.
    "business_id": "test_business_007",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "meta_campaign_plan_id": "00000000-0000-0000-0000-00000000b001",
    "performanceReport": {
        "pulled_at": "2026-05-13T07:00:00Z",
        "window_start": "2026-05-06T00:00:00Z",
        "window_end": "2026-05-13T00:00:00Z",
        "date_preset": "last_7d",
        "trigger_reason": "scheduled_daily",
        "raw_insights_json": {},
        "per_ad_metrics": [
            {
                "ad_id": "meta_ad_001",
                "variant_id": "v01",
                # ← Missing hook_id (and intent_filter_id) — violates required.
                "spend": 10.0,
                "impressions": 1000,
                "clicks": 10,
                "conversions": 1,
            }
        ],
        "per_adset_metrics": [],
        "per_campaign_metrics": {
            "spend": 10.0,
            "impressions": 1000,
            "clicks": 10,
            "conversions": 1,
        },
        "action_id": None,
    },
}


ANALYTICS_REPORT_VALID: dict = {
    # Summary report, not in lockout, recommendations include a budget edit.
    "business_id": "test_business_007",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "analyticsReport": {
        "report_type": "summary",
        "period": {
            "window_start": "2026-05-06T00:00:00Z",
            "window_end": "2026-05-13T00:00:00Z",
        },
        "findings": [
            {
                "observation": "Ad v01 outperforms v02 on CPA by 3x; concentrate budget on v01.",
                "sample_size": 24,
                "supporting_metric": "CPA",
                "affects": {
                    "variant_ids": ["v01_show_launch", "v02_show_launch"],
                    "ad_ids": ["meta_ad_001", "meta_ad_002"],
                    "placements": [],
                },
            }
        ],
        "recommendations": [
            {
                "action_type": "PAUSE_META_AD",
                "target": {"ad_id": "meta_ad_002"},
                "budget_direction": "na",
                "rationale": "Variant v02 CPA $14.58 exceeds $10 working ceiling on a $25/day campaign; reallocate budget to v01.",
                "rule_id": "analytics.cpa_above_floor",
                "rule_inputs": {"observed_cpa": 14.58, "ceiling": 10.00},
            }
        ],
        "edit_lockout_status": {
            "in_lockout": False,
            "lockout_reason": "",
            "campaign_age_days": 12,
            "hours_since_last_meaningful_edit": 120,
            "weekly_conversions": 24,
        },
        "telemetry": {
            "brief_id": "00000000-0000-0000-0000-000000000bbb",
            "variant_ids": ["v01_show_launch", "v02_show_launch"],
            "hook_ids": [
                "11111111-1111-1111-1111-111111111aaa",
                "11111111-1111-1111-1111-111111111bbb",
            ],
            "intent_filter_ids": ["22222222-2222-2222-2222-222222222aaa"],
            "matrix_test_id": None,
        },
        "trigger_reason": "scheduled_weekly",
        "flagged_for_emergency_pause": False,
        "flagged_for_emergency_pause_reason": "",
        "notes": "two-variant run; v02 consistently underperforms — pause recommended.",
    },
    "nextAgentsToRun": ["review"],
}


ANALYTICS_REPORT_BAD_LOCKOUT_BUT_EDIT_RECOMMENDED: dict = {
    # edit_lockout_status.in_lockout=true triggers the if/then restricting recommendations
    # to {WAIT, ANALYTICS_SUMMARY, PULL_META_PERFORMANCE}. This fixture recommends
    # EDIT_META_AD_SET_BUDGET while in lockout — should fail the items enum.
    "business_id": "test_business_007",
    "campaign_brief_id": "00000000-0000-0000-0000-000000000aaa",
    "analyticsReport": {
        "report_type": "summary",
        "period": {
            "window_start": "2026-05-09T00:00:00Z",
            "window_end": "2026-05-13T00:00:00Z",
        },
        "findings": [],
        "recommendations": [
            {
                "action_type": "EDIT_META_AD_SET_BUDGET",  # ← bad: edit in lockout
                "target": {"ad_set_id": "meta_adset_001"},
                "budget_direction": "increase",
                "rationale": "CPA trending under $10 — increase budget. (Lockout violated.)",
                "rule_id": "analytics.scale_up_winner",
                "rule_inputs": {},
            }
        ],
        "edit_lockout_status": {
            "in_lockout": True,
            "lockout_reason": "age<7d (campaign created 4 days ago)",
            "campaign_age_days": 4,
            "hours_since_last_meaningful_edit": 96,
            "weekly_conversions": 9,
        },
        "telemetry": {
            "brief_id": "00000000-0000-0000-0000-000000000bbb",
            "variant_ids": ["v01_show_launch"],
            "hook_ids": ["11111111-1111-1111-1111-111111111aaa"],
            "intent_filter_ids": ["22222222-2222-2222-2222-222222222aaa"],
            "matrix_test_id": None,
        },
        "trigger_reason": "scheduled_daily",
        "flagged_for_emergency_pause": False,
        "flagged_for_emergency_pause_reason": "",
    },
}


CREATIVE_LEARNING_VALID: dict = {
    # Three surfaced learnings, each at the D-021 sample_size floor or above.
    "business_id": "test_business_007",
    "creativeLearning": {
        "window_end": "2026-05-13T00:00:00Z",
        "surfaced": [
            {
                "scope": "attribute",
                "axis_key": "voiceover_tone",
                "axis_value": "enthusiastic",
                "sample_size": 5,
                "win_rate": 0.80,
                "confidence_interval": {
                    "low": 0.45,
                    "high": 0.97,
                    "method": "bootstrap_percentile",
                    "bootstrap_iterations": 1000,
                },
                "recommendation_text": "Bias toward voiceover_tone=enthusiastic; 5 winners cleared the floor with mean CPA $11 vs portfolio mean $20.",
            },
            {
                "scope": "hook",
                "axis_key": "hook_id",
                "axis_value": "11111111-1111-1111-1111-111111111aaa",
                "sample_size": 3,
                "win_rate": 0.67,
                "confidence_interval": {
                    "low": 0.20,
                    "high": 0.95,
                    "method": "bootstrap_percentile",
                    "bootstrap_iterations": 1000,
                },
                "recommendation_text": "Reuse hook 11111111-...-aaa in next variant; cleared floor with 3 winners in trailing 30d.",
            },
        ],
        "notes": "trailing 30d window; 11 axis values surfaced — 2 cleared the sample_size >= 3 floor.",
    },
}


CREATIVE_LEARNING_BAD_SAMPLE_SIZE_BELOW_FLOOR: dict = {
    # surfaced[0].sample_size=2 — below the D-021 floor of 3. Should trip the minimum:3
    # enforcement on the schema (and the storage CHECK reinforces).
    "business_id": "test_business_007",
    "creativeLearning": {
        "window_end": "2026-05-13T00:00:00Z",
        "surfaced": [
            {
                "scope": "attribute",
                "axis_key": "color_palette",
                "axis_value": "warm_orange",
                "sample_size": 2,  # ← bad: below the D-021 floor
                "win_rate": 1.0,
                "confidence_interval": {"low": 0.0, "high": 1.0},
                "recommendation_text": "warm_orange wins.",
            }
        ],
    },
}


# ─────────────────────────────────────────────────────────────────────────────
# Test runner
# ─────────────────────────────────────────────────────────────────────────────


def _run_case(name: str, schema_path: Path, instance: dict, should_pass: bool) -> bool:
    schema = load_schema(schema_path)
    errors = validate(instance, schema)
    passed = (len(errors) == 0)
    expected_label = "PASS expected" if should_pass else "FAIL expected"
    actual_label = "PASS actual" if passed else "FAIL actual"
    if passed == should_pass:
        print(f"OK   {name:60s} ({expected_label}, {actual_label})")
        return True
    print(f"BAD  {name:60s} ({expected_label}, {actual_label})")
    for e in errors[:10]:
        print(f"      {e['path']}: {e['message']}")
    return False


def main() -> int:
    cases: list[tuple[str, Path, dict, bool]] = [
        (
            "CampaignBrief valid clean",
            SCHEMA_DIR / "CampaignBrief.schema.json",
            CAMPAIGN_BRIEF_VALID,
            True,
        ),
        (
            "CampaignBrief bad (missing required, bad enum, extra root key)",
            SCHEMA_DIR / "CampaignBrief.schema.json",
            CAMPAIGN_BRIEF_BAD,
            False,
        ),
        (
            "AdsPlumbingReport valid clean",
            SCHEMA_DIR / "AdsPlumbingReport.schema.json",
            ADS_PLUMBING_VALID,
            True,
        ),
        (
            "AdsPlumbingReport bad (launch=>build invariant violated)",
            SCHEMA_DIR / "AdsPlumbingReport.schema.json",
            ADS_PLUMBING_BAD_INVARIANT,
            False,
        ),
        (
            "ResearchAndPositioning valid clean",
            SCHEMA_DIR / "ResearchAndPositioning.schema.json",
            RESEARCH_VALID,
            True,
        ),
        (
            "ResearchAndPositioning bad (VOC non-assumption missing source)",
            SCHEMA_DIR / "ResearchAndPositioning.schema.json",
            RESEARCH_BAD_VOC,
            False,
        ),
        (
            "CreativeBrief valid (no matrix)",
            SCHEMA_DIR / "CreativeBrief.schema.json",
            CREATIVE_BRIEF_VALID_NO_MATRIX,
            True,
        ),
        (
            "CreativeBrief bad (matrix on, variant missing matrixCoords)",
            SCHEMA_DIR / "CreativeBrief.schema.json",
            CREATIVE_BRIEF_MATRIX_ON_MISSING_COORDS,
            False,
        ),
        (
            "MetaCampaignPlan valid (daily budget, single ad set, single ad)",
            SCHEMA_DIR / "MetaCampaignPlan.schema.json",
            META_CAMPAIGN_PLAN_VALID,
            True,
        ),
        (
            "MetaCampaignPlan bad (budgetMode=daily but dailyBudgetCents missing)",
            SCHEMA_DIR / "MetaCampaignPlan.schema.json",
            META_CAMPAIGN_PLAN_BAD_BUDGET_INVARIANT,
            False,
        ),
        (
            "ComplianceLintResult valid clean (passed=true, warning only)",
            SCHEMA_DIR / "ComplianceLintResult.schema.json",
            COMPLIANCE_LINT_VALID,
            True,
        ),
        (
            "ComplianceLintResult bad (passed=true with severity='block' rule)",
            SCHEMA_DIR / "ComplianceLintResult.schema.json",
            COMPLIANCE_LINT_BAD_PASSED_WITH_BLOCK,
            False,
        ),
        (
            "ReviewReport valid (pre_launch, approved, no findings)",
            SCHEMA_DIR / "ReviewReport.schema.json",
            REVIEW_REPORT_VALID_PRE_LAUNCH,
            True,
        ),
        (
            "ReviewReport bad (mode=pre_launch missing meta_campaign_plan_id)",
            SCHEMA_DIR / "ReviewReport.schema.json",
            REVIEW_REPORT_BAD_PRE_LAUNCH_MISSING_PLAN_ID,
            False,
        ),
        (
            "ApprovalCard valid (build class, plumbing buildEligible)",
            SCHEMA_DIR / "ApprovalCard.schema.json",
            APPROVAL_CARD_VALID_BUILD,
            True,
        ),
        (
            "ApprovalCard bad (action_type=LAUNCH but launchEligible=false)",
            SCHEMA_DIR / "ApprovalCard.schema.json",
            APPROVAL_CARD_BAD_LAUNCH_PLUMBING_NOT_ELIGIBLE,
            False,
        ),
        (
            "ApprovalDecision valid (approved/build, secondary not required)",
            SCHEMA_DIR / "ApprovalDecision.schema.json",
            APPROVAL_DECISION_VALID_APPROVED_BUILD,
            True,
        ),
        (
            "ApprovalDecision bad (decision='edit' but edited_payload missing)",
            SCHEMA_DIR / "ApprovalDecision.schema.json",
            APPROVAL_DECISION_BAD_EDIT_MISSING_PAYLOAD,
            False,
        ),
        (
            "ExecutionResult valid (ok dry-run, exit 0, stderr empty)",
            SCHEMA_DIR / "ExecutionResult.schema.json",
            EXECUTION_RESULT_VALID_OK_DRY_RUN,
            True,
        ),
        (
            "ExecutionResult bad (status='ok' but exit_code=4)",
            SCHEMA_DIR / "ExecutionResult.schema.json",
            EXECUTION_RESULT_BAD_OK_BUT_EXIT_NONZERO,
            False,
        ),
        (
            "ProducedAssets valid (single image, no matrix)",
            SCHEMA_DIR / "ProducedAssets.schema.json",
            PRODUCED_ASSETS_VALID,
            True,
        ),
        (
            "ProducedAssets bad (asset_type=voiceover missing voiceover_script)",
            SCHEMA_DIR / "ProducedAssets.schema.json",
            PRODUCED_ASSETS_BAD_VOICEOVER_MISSING_SCRIPT,
            False,
        ),
        (
            "PerformanceReport valid (scheduled_daily, two ads, full D-021 keys)",
            SCHEMA_DIR / "PerformanceReport.schema.json",
            PERFORMANCE_REPORT_VALID,
            True,
        ),
        (
            "PerformanceReport bad (per_ad_metrics entry missing hook_id)",
            SCHEMA_DIR / "PerformanceReport.schema.json",
            PERFORMANCE_REPORT_BAD_AD_MISSING_HOOK_ID,
            False,
        ),
        (
            "AnalyticsReport valid (summary, not in lockout, PAUSE_META_AD recommendation)",
            SCHEMA_DIR / "AnalyticsReport.schema.json",
            ANALYTICS_REPORT_VALID,
            True,
        ),
        (
            "AnalyticsReport bad (in_lockout=true but EDIT_META_AD_SET_BUDGET recommended)",
            SCHEMA_DIR / "AnalyticsReport.schema.json",
            ANALYTICS_REPORT_BAD_LOCKOUT_BUT_EDIT_RECOMMENDED,
            False,
        ),
        (
            "CreativeLearning valid (3-sample floor cleared on two axes)",
            SCHEMA_DIR / "CreativeLearning.schema.json",
            CREATIVE_LEARNING_VALID,
            True,
        ),
        (
            "CreativeLearning bad (sample_size=2 below D-021 floor of 3)",
            SCHEMA_DIR / "CreativeLearning.schema.json",
            CREATIVE_LEARNING_BAD_SAMPLE_SIZE_BELOW_FLOOR,
            False,
        ),
    ]
    results = [_run_case(*c) for c in cases]
    passed = sum(results)
    total = len(results)
    print(f"\n{passed}/{total} cases passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
