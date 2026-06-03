# compliance_lint

Deterministic regex-based compliance gate for ad concepts. Runs before the Review Agent (#5) per **D-015**, and the per-asset result it produces is later persisted to `marketing.compliance_lint_results` per **D-020** (the caller writes the row, not this module).

This module is **pure offline** — no HTTP, no DB calls, no external dependencies. Only the Python standard library. It loads JSON rule packs, evaluates a single concept's text against every regex, and returns a structured pass/fail result.

Behavioral contract from D-015 is unchanged: lint failure halts the pipeline, the Review Agent is not invoked, and the Creative agent regenerates with lint failure reasons in the prompt.

## Language choice

Python 3 (standard library only). The project root has no `package.json`, `tsconfig.json`, or `node_modules/`, so per the build spec Python is the safer Windows-friendly default. Python 3.14 is available on this machine.

## File map

```
lib/compliance_lint/
├── README.md                          # this file
├── lint.py                            # executor: lint_concept(concept) -> dict
├── lint_test.py                       # smoke test, run directly with `python`
└── rule_packs/
    ├── forbidden_phrases.json         # baseline + dynamic overlay target
    ├── medical_claims.json            # ~20 medical/clinical claim patterns
    ├── hype_language.json             # ~20 hype/superlative/clickbait patterns
    └── personal_attributes.json       # ~18 Meta personal-attributes patterns
```

## Public API

```python
from lib.compliance_lint.lint import lint_concept

result = lint_concept({
    "copy": {
        "primaryText": "...",
        "headline": "...",
        "description": "...",
        "cta": "..."
    },
    "asset_text": {
        "ocr_text": ""  # caller pre-runs OCR; OCR is Phase 0.26.3
    },
    "business_forbidden_claims": ["..."]  # from marketing.business_profiles.forbidden_claims
})

# result shape:
# {
#   "passed": bool,                    # False if any block-severity rule matched
#   "rule_pack_versions": {            # versions of every pack loaded
#     "medical_claims": "0.1.0",
#     "hype_language": "0.1.0",
#     "personal_attributes": "0.1.0",
#     "forbidden_phrases": "0.1.0"
#   },
#   "failed_rules": [                  # block-severity matches
#     {
#       "rule_id": "med_001_cure_claim",
#       "pack_id": "medical_claims",
#       "matched_text": "cure your",
#       "severity": "block",
#       "suggested_fix": "..."
#     },
#     ...
#   ],
#   "warnings": [                      # warn-severity matches; do not fail the gate
#     ...
#   ]
# }
```

## How OCR fits

This module does not do OCR. The caller (Phase 5 Review pipeline) is responsible for running OCR on the rendered asset and passing the extracted text in as `asset_text.ocr_text`. The text from OCR is concatenated into the search corpus alongside copy fields, so any forbidden phrase that appears as overlay text on an image is caught by the same rule packs.

OCR confidence check (Phase 0.26.3) is a separate concern handled by a separate module.

## Dynamic forbidden_claims overlay

The committed `forbidden_phrases.json` holds only shape-illustrative baseline rules — no client-specific phrases live in this repo per **D-024**.

At runtime, the caller passes `business_forbidden_claims: list[str]` from `marketing.business_profiles.forbidden_claims`. Each phrase is:

- `re.escape`d so callers pass literal phrases, not regex
- compiled with `re.IGNORECASE`
- assigned a synthetic rule_id of the form `fbd_dyn_001`, `fbd_dyn_002`, ...
- treated as `block` severity (per-business forbidden = hard block)

These dynamic rules are merged into the `forbidden_phrases` pack at evaluation time only. They never get written back to the JSON file.

## Rule-entry shape

Every rule across every pack uses the same shape:

```json
{
  "rule_id": "med_001_cure_claim",
  "pattern": "(?i)\\bcure[sd]?\\s+(your|my|the)\\b",
  "severity": "block",
  "rationale": "Meta policy: prohibits direct cure claims for health conditions",
  "suggested_fix": "Replace 'cure' with 'help with' or 'support'..."
}
```

- `rule_id` — prefix indicates pack: `med_`, `hype_`, `attr_`, `fbd_`. Three-digit ordinal. Dynamic forbidden rules use `fbd_dyn_NNN`.
- `pattern` — Python `re` flavor. `(?i)` for case-insensitive; `\b` for word boundaries (use generously to reduce false positives).
- `severity` — `"block"` (fails the gate) or `"warn"` (recorded in `warnings`, does not fail).
- `rationale` — references Meta policy category, never a specific business (D-024).
- `suggested_fix` — concrete rewrite the Creative agent can act on.

## How to add a rule

1. Open the relevant pack JSON (`medical_claims.json`, `hype_language.json`, `personal_attributes.json`, or — only for shape stubs — `forbidden_phrases.json`).
2. Append a new entry to the `rules` array with the next ordinal in the pack's prefix.
3. **Test mentally**: does the regex fire on the phrasing you want? Does it avoid firing on adjacent innocent words? Use `\b` boundaries unless you have a reason not to.
4. **Bump `rule_pack_version`** at the top of the file per the semver policy below — D-020 requires `rule_pack_version` to be persisted per row, so version changes are how Analytics can correlate result history with rule-pack evolution.
5. Run `python lib/compliance_lint/lint_test.py` to confirm nothing regressed.
6. If the new rule changes the gate decision on previously-evaluated assets, the Phase 5 pipeline can re-run history filtered by `rule_pack_version` to find affected rows.

### How to bump `rule_pack_version`

Semver. Per pack, independent of other packs:

| Change | Bump |
|---|---|
| Typo fix in a rationale or `suggested_fix`; no regex change | patch (e.g. `0.1.0` -> `0.1.1`) |
| New rule added, no existing rule removed or weakened | minor (e.g. `0.1.0` -> `0.2.0`) |
| Existing rule's regex changed in a way that changes its match set; or a rule removed; or `severity` flipped | major (e.g. `0.1.0` -> `1.0.0`) |

The reason for the strict major bump on regex-changes: D-020's `rule_pack_version` per row is what lets us re-run history when rules evolve. A silent regex tweak that changes the match set without bumping version makes that replay misleading.

## Smoke test

```
python lib/compliance_lint/lint_test.py
```

Three cases:

- **Case A** — generic placeholder concept (test_business_001); should pass.
- **Case B** — deliberately bad concept hitting medical_claims, hype_language, and personal_attributes; should fail with 3+ block matches across all three packs.
- **Case C** — dynamic `business_forbidden_claims: ["weight loss"]` overlay with matching copy; should record a `fbd_dyn_001` match and fail.

Exits 0 if all pass, 1 otherwise. The Phase 5 build will run this as part of CI.

## Pointers

- **D-015** (`DECISIONS.md`) — why this module exists; behavioral contract.
- **D-020** (`DECISIONS.md`) — per-asset row in `marketing.compliance_lint_results`; `rule_pack_version` persistence requirement.
- **D-024** (`DECISIONS.md`) — reproducibility: no client identifiers in committed source.
- **Phase 0.26** (`PLAN.md`) — subtasks 0.26.1 through 0.26.4. This module satisfies 0.26.1 and 0.26.2; 0.26.3 (OCR readability) is a sibling concern; 0.26.4 (hook into Review Agent) is Phase 5.

## Known regex tradeoffs (for future tuning)

- The medical pack has overlapping patterns that can match the same phrase under different rule_ids (e.g. `guaranteed results` fires both `med_010` and `hype_001`). That is intentional — the gate failure is the same either way, and downstream analytics can see which policy categories the same copy violated.
- Word-boundary `\b` is used aggressively. Phrases with leading or trailing punctuation may slip past; the dynamic forbidden overlay deliberately omits `\b` because operator-supplied phrases may include punctuation.
- `\w+` is used as a wildcard in several rules (e.g. `med_002_cure_for_condition`). This will match more than just medical conditions; the rationale-and-severity pairing accepts that false-positive risk in exchange for catching novel framing.
- Personal-attributes rules use possessive forms (`your anxiety`) which can collide with conversational copy where "your" refers to the audience's own framing of a goal. Operators can downgrade specific rules to `warn` if their offer category surfaces too many false positives.
