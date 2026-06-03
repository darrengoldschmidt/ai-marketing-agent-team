"""
compliance_lint executor (D-015, D-020).

Pure offline, deterministic. No external dependencies, no HTTP, no DB calls.

Public entry point:
    lint_concept(concept: dict) -> dict

The caller (the Phase 5 Review pipeline) is responsible for writing the result
to marketing.compliance_lint_results. This module only evaluates.

See README.md in this directory for the contract.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# Resolve rule_packs/ relative to THIS module, not the caller's cwd.
_MODULE_DIR = Path(__file__).resolve().parent
_RULE_PACKS_DIR = _MODULE_DIR / "rule_packs"

# Pack files we always load. Ordering is deterministic but not load-bearing —
# every rule is evaluated independently.
_PACK_FILES = [
    "medical_claims.json",
    "hype_language.json",
    "personal_attributes.json",
    "forbidden_phrases.json",
]


class RulePackError(Exception):
    """Raised when a rule pack is malformed (bad JSON, bad regex, missing keys)."""


def _load_pack(path: Path) -> dict[str, Any]:
    """Load a rule pack JSON file and pre-compile every regex.

    Fails loudly on malformed regex or missing required keys — D-015 says lint
    is the deterministic floor; silently skipping a broken rule would erode
    that guarantee.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise RulePackError(f"Rule pack {path.name} is not valid JSON: {e}") from e

    for required in ("rule_pack_id", "rule_pack_version", "rules"):
        if required not in raw:
            raise RulePackError(
                f"Rule pack {path.name} is missing required key '{required}'"
            )

    compiled_rules = []
    for idx, rule in enumerate(raw["rules"]):
        for required in ("rule_id", "pattern", "severity"):
            if required not in rule:
                raise RulePackError(
                    f"Rule pack {path.name} rule #{idx} missing '{required}'"
                )
        if rule["severity"] not in ("block", "warn"):
            raise RulePackError(
                f"Rule pack {path.name} rule '{rule['rule_id']}' has invalid "
                f"severity '{rule['severity']}'; must be 'block' or 'warn'"
            )
        try:
            compiled = re.compile(rule["pattern"])
        except re.error as e:
            raise RulePackError(
                f"Rule pack {path.name} rule '{rule['rule_id']}' has invalid "
                f"regex: {e}"
            ) from e
        compiled_rules.append(
            {
                "rule_id": rule["rule_id"],
                "compiled": compiled,
                "severity": rule["severity"],
                "rationale": rule.get("rationale", ""),
                "suggested_fix": rule.get("suggested_fix", ""),
            }
        )

    return {
        "rule_pack_id": raw["rule_pack_id"],
        "rule_pack_version": raw["rule_pack_version"],
        "rules": compiled_rules,
    }


def _load_all_packs() -> list[dict[str, Any]]:
    """Load every rule pack from this module's rule_packs/ directory."""
    packs = []
    for filename in _PACK_FILES:
        path = _RULE_PACKS_DIR / filename
        if not path.exists():
            raise RulePackError(f"Rule pack file not found: {path}")
        packs.append(_load_pack(path))
    return packs


def _build_corpus(concept: dict[str, Any]) -> str:
    """Join all searchable text into a single corpus.

    Per spec: copy.primaryText + " " + copy.headline + " " + copy.description
    + " " + copy.cta + " " + asset_text.ocr_text.

    Missing fields are treated as empty strings — this module is permissive on
    shape so callers can pass partial concepts during creative iteration.
    """
    copy = concept.get("copy", {}) or {}
    asset_text = concept.get("asset_text", {}) or {}
    parts = [
        copy.get("primaryText") or "",
        copy.get("headline") or "",
        copy.get("description") or "",
        copy.get("cta") or "",
        asset_text.get("ocr_text") or "",
    ]
    return " ".join(parts)


def _build_dynamic_forbidden_rules(
    business_forbidden_claims: list[str],
) -> list[dict[str, Any]]:
    """Build runtime rules for per-business forbidden phrases.

    Per D-015 / D-024: the real per-business phrases live in
    marketing.business_profiles.forbidden_claims and are passed in at runtime.
    Each is escaped (so callers can pass literal phrases, not regex) and
    matched case-insensitively. Recorded under the forbidden_phrases pack as
    fbd_dyn_NNN rules.
    """
    rules = []
    for idx, phrase in enumerate(business_forbidden_claims, start=1):
        if not phrase or not isinstance(phrase, str):
            continue
        # Escape the literal phrase, match case-insensitively, surround with
        # word boundaries where possible. We do NOT add \b here because the
        # phrase may start or end with punctuation; leave it as a literal
        # substring match (case-insensitive). This is the safest default for
        # operator-supplied phrases.
        pattern = re.compile(re.escape(phrase), re.IGNORECASE)
        rules.append(
            {
                "rule_id": f"fbd_dyn_{idx:03d}",
                "compiled": pattern,
                "severity": "block",
                "rationale": "Per-business forbidden phrase from business_profiles.forbidden_claims",
                "suggested_fix": f"Remove or replace the phrase: '{phrase}'",
                "_source_phrase": phrase,
            }
        )
    return rules


def _build_learned_block_rules(
    learned_blocks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build runtime rules from D-051 marketing.prompt_blocks rows.

    Each block row has shape (subset that this function reads):
      {
        "block_id": "<uuid>",
        "phrase_or_pattern": str,
        "is_regex": bool,
        "surface": "meta_review" | "replicate" | ... | "ocr_overlay",
        "severity": "hard_block" | "soft_warn",
        "notes": str | None,  # optional
      }

    Mapping:
      severity='hard_block' → rule severity='block' (refuses at pre-gate)
      severity='soft_warn'  → rule severity='warn'  (surfaces in warnings[])
      is_regex=True         → pattern compiled verbatim
      is_regex=False        → pattern compiled as re.escape(phrase), case-insensitive

    rule_id is formatted `learned_block_<surface>_<block_id_prefix>` so the
    Review Agent (#5) and Approval/Execution (#6) can immediately see which
    surface taught the lint pre-gate this rule. The prefix is the first 8
    chars of the block_id UUID — short, unique enough for human reading.

    Malformed entries (missing phrase, unknown severity, bad regex) are
    SKIPPED — the lint pre-gate cannot crash on a malformed learned block
    or the static pack discipline is lost. Skips are silent at the helper
    level; the caller is expected to surface them via DB-side audit.
    """
    rules: list[dict[str, Any]] = []
    for block in learned_blocks or []:
        if not isinstance(block, dict):
            continue
        phrase = block.get("phrase_or_pattern")
        if not phrase or not isinstance(phrase, str):
            continue
        severity = block.get("severity")
        if severity == "hard_block":
            rule_severity = "block"
        elif severity == "soft_warn":
            rule_severity = "warn"
        else:
            continue  # unknown severity — skip
        is_regex = bool(block.get("is_regex"))
        try:
            if is_regex:
                compiled = re.compile(phrase, re.IGNORECASE)
            else:
                compiled = re.compile(re.escape(phrase), re.IGNORECASE)
        except re.error:
            continue  # malformed regex on a stored row — skip
        block_id = str(block.get("block_id") or "")
        block_id_prefix = block_id[:8] if block_id else "unknown_"
        surface = block.get("surface") or "unknown_surface"
        rules.append(
            {
                "rule_id": f"learned_block_{surface}_{block_id_prefix}",
                "compiled": compiled,
                "severity": rule_severity,
                "rationale": (
                    f"D-051 learned block from surface={surface!r} "
                    f"(occurrence-driven; see marketing.prompt_blocks for full audit)."
                ),
                "suggested_fix": (
                    block.get("notes")
                    or f"This phrase was previously refused by {surface}. Rephrase or remove."
                ),
                "_source_phrase": phrase,
                "_source_surface": surface,
                "_source_block_id": block_id,
            }
        )
    return rules


def lint_concept(concept: dict[str, Any]) -> dict[str, Any]:
    """Evaluate an ad concept against all rule packs.

    Parameters
    ----------
    concept : dict
        {
            "copy": {
                "primaryText": str,
                "headline": str,
                "description": str,
                "cta": str
            },
            "asset_text": {
                "ocr_text": str | None  # OCR is done elsewhere; pass result here
            },
            "business_forbidden_claims": list[str]  # from business_profiles
        }

    Returns
    -------
    dict
        {
          "passed": bool,                       # False if any block-severity match
          "rule_pack_versions": {pack_id: version, ...},
          "failed_rules": [                     # block-severity matches
            {"rule_id", "pack_id", "matched_text", "severity", "suggested_fix"},
            ...
          ],
          "warnings": [                         # warn-severity matches
            {"rule_id", "pack_id", "matched_text", "severity", "suggested_fix"},
            ...
          ]
        }
    """
    packs = _load_all_packs()
    corpus = _build_corpus(concept)
    business_forbidden_claims = concept.get("business_forbidden_claims") or []
    dynamic_rules = _build_dynamic_forbidden_rules(business_forbidden_claims)

    # D-051: marketing.prompt_blocks rows for this business, pre-fetched by
    # the orchestrator. The lint module has no DB connection — it consumes
    # rows passed in. Pre-fetch query the orchestrator should run:
    #   SELECT block_id, phrase_or_pattern, is_regex, surface, severity, notes
    #     FROM marketing.prompt_blocks
    #    WHERE business_id = <campaign business_id>
    learned_blocks_input = concept.get("learned_blocks") or []
    learned_rules = _build_learned_block_rules(learned_blocks_input)

    rule_pack_versions: dict[str, str] = {}
    failed_rules: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for pack in packs:
        rule_pack_versions[pack["rule_pack_id"]] = pack["rule_pack_version"]
        # Inject dynamic forbidden rules into the forbidden_phrases pack only.
        rules_to_run = list(pack["rules"])
        if pack["rule_pack_id"] == "forbidden_phrases":
            rules_to_run.extend(dynamic_rules)
        for rule in rules_to_run:
            match = rule["compiled"].search(corpus)
            if match is None:
                continue
            entry = {
                "rule_id": rule["rule_id"],
                "pack_id": pack["rule_pack_id"],
                "matched_text": match.group(0),
                "severity": rule["severity"],
                "suggested_fix": rule["suggested_fix"],
            }
            if rule["severity"] == "block":
                failed_rules.append(entry)
            else:
                warnings.append(entry)

    # D-051: learned blocks run as a separate pseudo-pack so the rule_pack
    # taxonomy stays clean. They appear in rule_pack_versions under the
    # synthetic pack id 'learned_blocks_d051' with version='dynamic' (no
    # static-file version because they evolve at write time per business).
    if learned_rules:
        rule_pack_versions["learned_blocks_d051"] = "dynamic"
    for rule in learned_rules:
        match = rule["compiled"].search(corpus)
        if match is None:
            continue
        entry = {
            "rule_id": rule["rule_id"],
            "pack_id": "learned_blocks_d051",
            "matched_text": match.group(0),
            "severity": rule["severity"],
            "suggested_fix": rule["suggested_fix"],
        }
        if rule["severity"] == "block":
            failed_rules.append(entry)
        else:
            warnings.append(entry)

    return {
        "passed": len(failed_rules) == 0,
        "rule_pack_versions": rule_pack_versions,
        "failed_rules": failed_rules,
        "warnings": warnings,
    }
