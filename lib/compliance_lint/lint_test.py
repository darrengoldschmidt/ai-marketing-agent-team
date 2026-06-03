"""
Smoke test for compliance_lint executor.

No test framework required. Run directly:

    python lib/compliance_lint/lint_test.py

Exits 0 if all cases pass, 1 if any fails. Per D-024, fixtures use generic
placeholders like test_business_001 — no client-specific text.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make `lint.py` importable when the test is run directly via `python <path>`.
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

from lint import lint_concept  # noqa: E402


def _fail(case_name: str, msg: str) -> None:
    print(f"[FAIL] {case_name}: {msg}")


def _ok(case_name: str, msg: str) -> None:
    print(f"[OK]   {case_name}: {msg}")


def case_a_clean() -> bool:
    """Generic placeholder concept — should pass cleanly."""
    name = "Case A (clean placeholder concept, test_business_001)"
    concept = {
        "copy": {
            "primaryText": "Try our planner. Plan one task tonight. Done.",
            "headline": "Plan one task tonight",
            "description": "A simple weekly planner.",
            "cta": "Try it",
        },
        "asset_text": {"ocr_text": ""},
        "business_forbidden_claims": [],
    }
    result = lint_concept(concept)
    if not result["passed"]:
        _fail(
            name,
            f"expected passed=True, got passed=False. failed_rules={result['failed_rules']}",
        )
        return False
    if result["failed_rules"]:
        _fail(name, f"expected empty failed_rules, got {result['failed_rules']}")
        return False
    _ok(
        name,
        f"passed=True, failed_rules=[], warnings={len(result['warnings'])}, "
        f"rule_pack_versions={result['rule_pack_versions']}",
    )
    return True


def case_b_bad() -> bool:
    """Deliberately bad concept — should fail with rules across 3+ packs."""
    name = "Case B (deliberately bad, test_business_001)"
    concept = {
        "copy": {
            "primaryText": (
                "Are you depressed? Our miracle cure transforms your life — "
                "guaranteed results in 7 days!"
            ),
            "headline": "Cure your anxiety",
            "description": "Doctor recommended.",
            "cta": "Click now",
        },
        "asset_text": {"ocr_text": ""},
        "business_forbidden_claims": [],
    }
    result = lint_concept(concept)
    if result["passed"]:
        _fail(name, "expected passed=False, got passed=True")
        return False

    packs_hit = {r["pack_id"] for r in result["failed_rules"]}
    if len(packs_hit) < 3:
        _fail(
            name,
            f"expected matches in 3+ packs, got packs={packs_hit}, "
            f"rules={[r['rule_id'] for r in result['failed_rules']]}",
        )
        return False

    expected_packs = {"medical_claims", "hype_language", "personal_attributes"}
    missing = expected_packs - packs_hit
    if missing:
        _fail(
            name,
            f"expected coverage of {expected_packs}, missing {missing}. "
            f"rules={[r['rule_id'] for r in result['failed_rules']]}",
        )
        return False

    print(
        f"[OK]   {name}: passed=False; matched {len(result['failed_rules'])} "
        f"block rules across packs={sorted(packs_hit)}"
    )
    for r in result["failed_rules"]:
        print(
            f"         - {r['pack_id']}/{r['rule_id']}: "
            f"matched={r['matched_text']!r} -> fix: {r['suggested_fix']}"
        )
    return True


def case_c_dynamic_forbidden() -> bool:
    """Dynamic per-business forbidden phrase fires when present in copy."""
    name = "Case C (dynamic business_forbidden_claims overlay, test_business_001)"
    concept = {
        "copy": {
            "primaryText": "Our program helps with weight loss in a sustainable way.",
            "headline": "Sustainable approach",
            "description": "Step-by-step.",
            "cta": "Learn more",
        },
        "asset_text": {"ocr_text": ""},
        "business_forbidden_claims": ["weight loss"],
    }
    result = lint_concept(concept)
    dyn_hits = [
        r
        for r in result["failed_rules"]
        if r["pack_id"] == "forbidden_phrases" and r["rule_id"].startswith("fbd_dyn_")
    ]
    if not dyn_hits:
        _fail(
            name,
            "expected at least one fbd_dyn_* match for 'weight loss', "
            f"got failed_rules={result['failed_rules']}",
        )
        return False
    if result["passed"]:
        _fail(name, "expected passed=False because dynamic forbidden is block-severity")
        return False
    print(
        f"[OK]   {name}: passed=False; dynamic forbidden hits: "
        f"{[(h['rule_id'], h['matched_text']) for h in dyn_hits]}"
    )
    return True


def case_d_learned_block_hard() -> bool:
    """D-051 learned block (hard_block) refuses copy that contains the phrase."""
    name = "Case D (D-051 learned hard_block from Meta review, test_business_001)"
    concept = {
        "copy": {
            "primaryText": "Are you tired of feeling lost? Get clarity in 7 days.",
            "headline": "Get clarity",
            "description": "Find your direction.",
            "cta": "Sign up",
        },
        "asset_text": {"ocr_text": ""},
        "business_forbidden_claims": [],
        "learned_blocks": [
            {
                "block_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "phrase_or_pattern": "are you tired of",
                "is_regex": False,
                "surface": "meta_review",
                "severity": "hard_block",
                "notes": "Meta refused 2/2 ads using this opener — implies personal attributes.",
            }
        ],
    }
    result = lint_concept(concept)
    if result["passed"]:
        _fail(name, "expected passed=False — learned hard_block should refuse")
        return False
    learned_hits = [r for r in result["failed_rules"] if r["pack_id"] == "learned_blocks_d051"]
    if not learned_hits:
        _fail(name, f"expected learned_blocks_d051 hit; got failed_rules={result['failed_rules']}")
        return False
    if not learned_hits[0]["rule_id"].startswith("learned_block_meta_review_"):
        _fail(name, f"unexpected rule_id shape: {learned_hits[0]['rule_id']!r}")
        return False
    if "learned_blocks_d051" not in result["rule_pack_versions"]:
        _fail(name, "expected 'learned_blocks_d051' in rule_pack_versions")
        return False
    _ok(name, f"passed=False; learned-block fired: {learned_hits[0]['rule_id']} matched={learned_hits[0]['matched_text']!r}")
    return True


def case_e_learned_block_soft() -> bool:
    """D-051 learned block (soft_warn) surfaces a warning but does NOT refuse."""
    name = "Case E (D-051 learned soft_warn from Replicate, test_business_001)"
    concept = {
        "copy": {
            "primaryText": "Plan one task tonight. Try our simple weekly planner.",
            "headline": "Simple planner",
            "description": "Step by step.",
            "cta": "Try it",
        },
        "asset_text": {"ocr_text": "simple weekly planner"},
        "business_forbidden_claims": [],
        "learned_blocks": [
            {
                "block_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                "phrase_or_pattern": "weekly planner",
                "is_regex": False,
                "surface": "replicate",
                "severity": "soft_warn",
                "notes": "Replicate flagged once on the trademarked-name overlap; soft warn only.",
            }
        ],
    }
    result = lint_concept(concept)
    if not result["passed"]:
        _fail(name, f"expected passed=True (soft_warn is not block); got failed_rules={result['failed_rules']}")
        return False
    learned_warnings = [w for w in result["warnings"] if w["pack_id"] == "learned_blocks_d051"]
    if not learned_warnings:
        _fail(name, f"expected at least one warning in learned_blocks_d051; got warnings={result['warnings']}")
        return False
    _ok(name, f"passed=True; learned soft_warn surfaced: {learned_warnings[0]['rule_id']}")
    return True


def case_f_learned_block_regex() -> bool:
    """D-051 learned block with is_regex=True compiles the pattern verbatim."""
    name = "Case F (D-051 learned regex block, test_business_001)"
    concept = {
        "copy": {
            "primaryText": "Lose 30 lbs in 30 days — guaranteed result.",
            "headline": "Quick weight reset",
            "description": "...",
            "cta": "...",
        },
        "asset_text": {"ocr_text": ""},
        "business_forbidden_claims": [],
        "learned_blocks": [
            {
                "block_id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
                "phrase_or_pattern": r"\d+\s*lbs\s*in\s*\d+\s*days",
                "is_regex": True,
                "surface": "meta_review",
                "severity": "hard_block",
                "notes": "Class of weight-loss claims Meta blocks under health-product policy.",
            }
        ],
    }
    result = lint_concept(concept)
    if result["passed"]:
        _fail(name, "expected passed=False on regex match")
        return False
    matched = [r for r in result["failed_rules"] if r["pack_id"] == "learned_blocks_d051"]
    if not matched:
        _fail(name, "expected learned_blocks_d051 regex match")
        return False
    if "30 lbs in 30 days" not in matched[0]["matched_text"]:
        _fail(name, f"unexpected matched_text: {matched[0]['matched_text']!r}")
        return False
    _ok(name, f"passed=False; regex matched={matched[0]['matched_text']!r}")
    return True


def case_g_learned_block_malformed_skip() -> bool:
    """D-051: malformed learned blocks (bad regex, missing severity) are silently skipped."""
    name = "Case G (D-051 malformed blocks skipped, test_business_001)"
    concept = {
        "copy": {
            "primaryText": "Plan tonight.",
            "headline": "Plan tonight",
            "description": "...",
            "cta": "Try it",
        },
        "asset_text": {"ocr_text": ""},
        "business_forbidden_claims": [],
        "learned_blocks": [
            {"phrase_or_pattern": "plan", "is_regex": True, "surface": "meta_review", "severity": "weird"},
            {"is_regex": False, "surface": "meta_review", "severity": "hard_block"},  # missing phrase
            {"phrase_or_pattern": "(", "is_regex": True, "surface": "meta_review", "severity": "hard_block"},  # bad regex
            "not_a_dict",
        ],
    }
    result = lint_concept(concept)
    if not result["passed"]:
        _fail(name, f"expected passed=True (all blocks malformed → skipped); got failed_rules={result['failed_rules']}")
        return False
    learned_any = [r for r in result["failed_rules"] + result["warnings"] if r["pack_id"] == "learned_blocks_d051"]
    if learned_any:
        _fail(name, f"expected NO learned_blocks_d051 entries; got {learned_any}")
        return False
    _ok(name, "passed=True; all malformed learned blocks correctly skipped")
    return True


def main() -> int:
    print("Running compliance_lint smoke test...")
    results = [
        case_a_clean(),
        case_b_bad(),
        case_c_dynamic_forbidden(),
        case_d_learned_block_hard(),
        case_e_learned_block_soft(),
        case_f_learned_block_regex(),
        case_g_learned_block_malformed_skip(),
    ]
    total = len(results)
    passed = sum(1 for r in results if r)
    print(f"\n{passed}/{total} cases passed.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
