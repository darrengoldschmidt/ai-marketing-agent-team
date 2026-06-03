"""
Phase B deterministic scoring for the ideation agent.

Takes a list of Phase-A angle candidates + the upstream research surfaces
(CompetitiveRecon, ResearchCorpus, ResearchAndPositioning, ResearchFoundation,
business_profile) and produces a top-N ranked IdeationReport body matching
schemas/IdeationReport.schema.json.

No LLM call. Pure stdlib. Mirrors lib/competitive_recon/aggregate.py's
deterministic-helper pattern.

Public API
----------
score_angles(candidates, *, business_id, cycle_id, window_end,
             recon=None, corpus=None, foundation=None,
             research_and_positioning=None, business_profile=None,
             top_n=5, include_all_candidates=False, weights=None)
    -> dict matching schemas/IdeationReport.schema.json

score_one_angle(angle, *, recon, corpus, foundation,
                research_and_positioning, business_profile)
    -> dict with {real_pain_match, anti_pattern_collision,
                  white_space_fit, brand_voice_fit, composite}

Scoring axes (all 0..1, except anti_pattern_collision where lower is better):

  real_pain_match
    Overlap between the angle.pain_named + angle.headline tokens and the
    union of:
      - researchCorpus.reddit_threads[].title + selftext + top_comments.body
        tokens (highest weight when present)
      - researchFoundation.audience_pain_themes[].name + .description tokens
      - competitiveRecon.white_space.audience supporting_evidence tokens
      - researchAndPositioning.audienceExcavation.painPoints tokens
    Token overlap = Jaccard over lowercased word sets, with stopwords removed.

  anti_pattern_collision  (LOWER is better; the composite math FLIPS it)
    Fraction of competitiveRecon.anti_patterns_to_avoid that this angle would
    likely trigger if rendered. An angle triggers an anti-pattern when:
      - its hook_pattern, audience_signal_implied, or style_preset_proposed
        contains a token also in the anti-pattern's anti_pattern string
      - its hook_pattern starts with "avoid_<X>" and X matches an anti-pattern
        (this case scores 0 — the angle is EXPLICITLY avoiding the pattern)
    Plus a smaller contribution from business_profile.anti_patterns_in_copy
    when the angle.headline shares tokens with those.

  white_space_fit
    Fraction of competitiveRecon.white_space[] rows that this angle clears.
    A row "clears" when:
      - white_space.axis='visual' AND white_space.claim equals
        angle.style_preset_proposed
      - white_space.axis='offer' AND white_space.claim equals
        angle.offer_type_proposed
      - white_space.axis='hook' AND (white_space.claim starts with 'avoid_'
        AND the suffix does NOT match angle.hook_pattern) — i.e., the angle
        is NOT echoing the over-claimed hook
      - white_space.axis='audience' AND there is token overlap between
        the row's rationale and angle.audience_signal_implied / pain_named

  brand_voice_fit
    Heuristic over business_profile.brand_voice.imagery_rules +
    anti_patterns_in_copy + anti_patterns_in_visuals. Starts at 1.0 (assume
    fit). Drops 0.20 per anti_pattern_in_copy phrase that token-overlaps
    angle.headline. Drops 0.20 per anti_pattern_in_visuals tag that
    token-overlaps angle.style_preset_proposed or audience_signal_implied.
    Floors at 0.

  composite (computed by score_angles, not score_one_angle)
    weights['real_pain_match'] * real_pain_match
      + weights['white_space_fit'] * white_space_fit
      + weights['brand_voice_fit'] * brand_voice_fit
      - weights['anti_pattern_collision'] * anti_pattern_collision
    Clamped to [0, 1].
"""

from __future__ import annotations

import re
from typing import Any


class ScoreError(RuntimeError):
    pass


DEFAULT_WEIGHTS = {
    "real_pain_match": 0.30,
    "white_space_fit": 0.30,
    "brand_voice_fit": 0.25,
    "anti_pattern_collision": 0.45,  # subtracted; weighted higher because a single
                                      # anti-pattern collision is more damaging than a
                                      # single white-space miss is helpful
}


# Short stopword list — kept inline since this is a stdlib-only module.
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "has", "have", "he", "her", "his", "i", "in", "is", "it", "its", "me",
    "my", "of", "on", "or", "she", "that", "the", "their", "them", "they",
    "this", "to", "too", "us", "very", "was", "we", "were", "will", "with",
    "you", "your", "yours", "do", "did", "done", "does", "doing", "go",
    "going", "get", "got", "getting", "make", "made", "making", "want",
    "wanted", "wanting", "need", "needed", "needing", "feel", "feeling",
    "felt", "just", "really", "actually", "always", "never", "only",
    "ever", "every", "all", "some", "any", "no", "not", "if", "when",
    "what", "which", "who", "whose", "where", "why", "how", "so", "than",
    "then", "there", "here", "out", "up", "down", "in", "into", "onto",
    "over", "under", "again", "more", "most", "less", "few", "many",
    "much", "before", "after",
})


_WORD_RE = re.compile(r"[a-z0-9]{3,}")


def _tokens(text: str | None) -> set[str]:
    """Lowercase words >=3 chars with stopwords removed."""
    if not text:
        return set()
    return {w for w in _WORD_RE.findall(str(text).lower()) if w not in _STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union > 0 else 0.0


def _stem_match(a: set[str], b: set[str], *, min_prefix_len: int = 5) -> set[str]:
    """Return tokens from `a` that match any token in `b` by shared >=N-char
    prefix. Crude stdlib-only stemmer substitute: catches athlete/athletic,
    performer/performance, motivator/motivation, train/trainer/training, etc.

    Returns the matched tokens FROM `a` (the angle side) so callers can keep
    semantics: an angle token is "covered" by the recon if either an exact
    match OR a prefix match exists.
    """
    if not a or not b:
        return set()
    matched: set[str] = set()
    for x in a:
        if len(x) < min_prefix_len:
            if x in b:
                matched.add(x)
            continue
        for y in b:
            if len(y) < min_prefix_len:
                continue
            # 5+ char shared prefix
            n = min(len(x), len(y))
            shared = 0
            for i in range(n):
                if x[i] == y[i]:
                    shared += 1
                else:
                    break
            if shared >= min_prefix_len:
                matched.add(x)
                break
    return matched


def _coverage(angle_tokens: set[str], target_text: str | None) -> float:
    """Fraction of angle_tokens that appear in target_text. Asymmetric vs Jaccard."""
    if not angle_tokens or not target_text:
        return 0.0
    target = _tokens(target_text)
    if not target:
        return 0.0
    return len(angle_tokens & target) / len(angle_tokens)


# ──────────────────────────────────────────────────────────────────────────
# Per-axis scoring primitives
# ──────────────────────────────────────────────────────────────────────────

def _score_real_pain_match(
    angle: dict,
    *,
    recon: dict | None,
    corpus: dict | None,
    foundation: dict | None,
    research_and_positioning: dict | None,
) -> float:
    angle_pain = _tokens(angle.get("pain_named", ""))
    angle_pain |= _tokens(angle.get("headline", ""))
    if not angle_pain:
        return 0.0

    # Build a corpus of pain-source text from every present surface.
    pain_corpus_parts: list[str] = []
    n_sources = 0

    if corpus and corpus.get("reddit_threads"):
        for thread in corpus["reddit_threads"][:30]:  # cap for cost
            pain_corpus_parts.append(thread.get("title", "") or "")
            pain_corpus_parts.append(thread.get("selftext", "") or "")
            for c in (thread.get("top_comments") or [])[:5]:
                pain_corpus_parts.append(c.get("body", "") or "")
        if pain_corpus_parts:
            n_sources += 1

    if foundation and foundation.get("audience_pain_themes"):
        for theme in foundation["audience_pain_themes"]:
            pain_corpus_parts.append(theme.get("name", "") or "")
            pain_corpus_parts.append(theme.get("description", "") or "")
        n_sources += 1

    if research_and_positioning:
        rap = research_and_positioning.get("researchAndPositioning", {})
        audience = rap.get("audienceExcavation", {})
        for p in (audience.get("painPoints") or []):
            pain_corpus_parts.append(str(p))
        for q in (audience.get("voiceOfCustomerQuotes") or []):
            pain_corpus_parts.append(q.get("text", "") or "")
        n_sources += 1

    if recon and recon.get("competitiveRecon"):
        body = recon["competitiveRecon"]
        for ws in (body.get("white_space") or []):
            if ws.get("axis") == "audience":
                pain_corpus_parts.append(ws.get("rationale", "") or "")
                for ev in (ws.get("supporting_evidence") or []):
                    pain_corpus_parts.append(str(ev))
        n_sources += 1 if recon.get("competitiveRecon") else 0

    if not pain_corpus_parts:
        return 0.0

    joined = " ".join(pain_corpus_parts)
    cov = _coverage(angle_pain, joined)
    return min(1.0, cov)


def _score_anti_pattern_collision(
    angle: dict,
    *,
    recon: dict | None,
    business_profile: dict | None,
) -> float:
    score = 0.0
    angle_hook = (angle.get("hook_pattern") or "").lower()
    angle_audience = (angle.get("audience_signal_implied") or "").lower()
    angle_style = (angle.get("style_preset_proposed") or "").lower()
    angle_headline = (angle.get("headline") or "").lower()
    angle_headline_tokens = _tokens(angle_headline)
    angle_combined_tags = f"{angle_hook} {angle_audience} {angle_style}"
    angle_combined_tokens = _tokens(angle_combined_tags)

    if recon and recon.get("competitiveRecon"):
        antis = recon["competitiveRecon"].get("anti_patterns_to_avoid") or []
        if antis:
            n_collisions = 0
            for ap in antis:
                ap_tag = (ap.get("anti_pattern") or "").lower()
                ap_tokens = _tokens(ap_tag.replace("_", " "))

                # Explicit-avoidance bypass: hook_pattern like "avoid_X" and X matches.
                if angle_hook.startswith("avoid_"):
                    avoided = angle_hook[6:]
                    if ap_tag in avoided or avoided in ap_tag:
                        continue  # this angle EXPLICITLY avoids this anti-pattern

                if not ap_tokens:
                    continue

                # Negation bypass: when the angle's combined tag string contains
                # an explicit negation prefix adjacent to a shared token (e.g.,
                # `non_athletic` or `not_athletic` in audience_signal_implied),
                # treat as no collision. The agent prompt should encourage
                # POSITIVE labels, but this heuristic catches honest negations.
                negation_clear = False
                shared_or_stemmed = (
                    (ap_tokens & angle_combined_tokens)
                    | (ap_tokens & angle_headline_tokens)
                    | _stem_match(angle_combined_tokens, ap_tokens)
                )
                for tok in shared_or_stemmed:
                    if (
                        f"non_{tok}" in angle_combined_tags
                        or f"not_{tok}" in angle_combined_tags
                        or f"no_{tok}" in angle_combined_tags
                        or f"non-{tok}" in angle_headline
                        or f"not {tok}" in angle_headline
                    ):
                        negation_clear = True
                        break
                if negation_clear:
                    continue

                if ap_tokens & angle_combined_tokens:
                    n_collisions += 1
                    continue
                if ap_tokens & angle_headline_tokens:
                    n_collisions += 1
                    continue
                # Stem-prefix match for closely-related roots (athlete/athletic,
                # motivator/motivation, train/trainer/training, etc).
                if _stem_match(angle_combined_tokens, ap_tokens):
                    n_collisions += 1
                    continue
                if _stem_match(angle_headline_tokens, ap_tokens):
                    n_collisions += 1
                    continue
            if antis:
                score += min(1.0, n_collisions / len(antis))

    if business_profile:
        anti_copy = business_profile.get("anti_patterns_in_copy") or []
        if anti_copy:
            n_copy_collisions = 0
            for phrase in anti_copy:
                phrase_tokens = _tokens(str(phrase))
                if phrase_tokens and phrase_tokens & angle_headline_tokens:
                    n_copy_collisions += 1
            score += min(1.0, n_copy_collisions / len(anti_copy)) * 0.5  # smaller weight

    return min(1.0, score)


def _score_white_space_fit(
    angle: dict,
    *,
    recon: dict | None,
) -> float:
    if not recon or not recon.get("competitiveRecon"):
        return 0.0
    white_space = recon["competitiveRecon"].get("white_space") or []
    if not white_space:
        return 0.0

    angle_style = angle.get("style_preset_proposed")
    angle_offer = angle.get("offer_type_proposed")
    angle_hook = angle.get("hook_pattern", "")
    angle_audience_tokens = _tokens(angle.get("audience_signal_implied", ""))
    angle_pain_tokens = _tokens(angle.get("pain_named", ""))

    cleared = 0
    for ws in white_space:
        axis = ws.get("axis")
        claim = ws.get("claim", "")
        if axis == "visual" and claim == angle_style:
            cleared += 1
        elif axis == "offer" and claim == angle_offer:
            cleared += 1
        elif axis == "hook" and claim.startswith("avoid_"):
            avoided = claim[6:]
            if avoided != angle_hook and avoided not in angle_hook:
                cleared += 1
        elif axis == "audience":
            rationale_tokens = _tokens(ws.get("rationale", ""))
            for ev in (ws.get("supporting_evidence") or []):
                rationale_tokens |= _tokens(ev)
            if rationale_tokens & (angle_audience_tokens | angle_pain_tokens):
                cleared += 1

    return min(1.0, cleared / len(white_space))


def _score_brand_voice_fit(
    angle: dict,
    *,
    business_profile: dict | None,
) -> float:
    if not business_profile:
        return 1.0  # no constraint set; assume fit
    score = 1.0
    headline_tokens = _tokens(angle.get("headline", ""))
    style = (angle.get("style_preset_proposed") or "").lower()
    audience = (angle.get("audience_signal_implied") or "").lower()
    style_audience_tokens = _tokens(f"{style} {audience}")

    anti_copy = business_profile.get("anti_patterns_in_copy") or []
    for phrase in anti_copy:
        phrase_tokens = _tokens(str(phrase))
        if not phrase_tokens:
            continue
        if phrase_tokens & headline_tokens or _stem_match(headline_tokens, phrase_tokens):
            score -= 0.20

    anti_visuals = business_profile.get("anti_patterns_in_visuals") or []
    for phrase in anti_visuals:
        phrase_tokens = _tokens(str(phrase))
        if not phrase_tokens:
            continue
        if phrase_tokens & style_audience_tokens or _stem_match(style_audience_tokens, phrase_tokens):
            score -= 0.20

    # imagery_rules are positive constraints; if angle.style_preset_proposed
    # matches a forbidden style listed there, that's a hit.
    brand_voice = business_profile.get("brand_voice") or {}
    imagery_rules = brand_voice.get("imagery_rules") or {}
    forbidden_styles = imagery_rules.get("forbidden_styles") or []
    if style and style in [s.lower() for s in forbidden_styles]:
        score -= 0.30

    return max(0.0, score)


def score_one_angle(
    angle: dict,
    *,
    recon: dict | None = None,
    corpus: dict | None = None,
    foundation: dict | None = None,
    research_and_positioning: dict | None = None,
    business_profile: dict | None = None,
) -> dict:
    """Per-axis scores for one angle. Composite NOT computed (caller supplies weights)."""
    return {
        "real_pain_match": _score_real_pain_match(
            angle,
            recon=recon, corpus=corpus, foundation=foundation,
            research_and_positioning=research_and_positioning,
        ),
        "anti_pattern_collision": _score_anti_pattern_collision(
            angle, recon=recon, business_profile=business_profile,
        ),
        "white_space_fit": _score_white_space_fit(angle, recon=recon),
        "brand_voice_fit": _score_brand_voice_fit(angle, business_profile=business_profile),
    }


def _composite(scores: dict, weights: dict) -> float:
    composite = (
        weights["real_pain_match"] * scores["real_pain_match"]
        + weights["white_space_fit"] * scores["white_space_fit"]
        + weights["brand_voice_fit"] * scores["brand_voice_fit"]
        - weights["anti_pattern_collision"] * scores["anti_pattern_collision"]
    )
    return max(0.0, min(1.0, composite))


def score_angles(
    candidates: list[dict],
    *,
    business_id: str,
    cycle_id: str,
    window_end: str,
    recon: dict | None = None,
    corpus: dict | None = None,
    foundation: dict | None = None,
    research_and_positioning: dict | None = None,
    business_profile: dict | None = None,
    top_n: int = 5,
    include_all_candidates: bool = False,
    weights: dict | None = None,
) -> dict:
    """Score candidates, narrow to top-N, return an IdeationReport dict.

    `candidates`: list of Phase-A angle dicts. Each MUST carry at minimum:
        angle_id, headline, pain_named, hook_pattern, offer_type_proposed,
        audience_signal_implied, style_preset_proposed.
    Missing fields → ScoreError. Callers (the agent) should pre-validate.
    """
    if not isinstance(candidates, list):
        raise ScoreError("candidates must be a list")
    if top_n < 1:
        raise ScoreError("top_n must be >= 1")

    weights = weights or DEFAULT_WEIGHTS

    REQUIRED_FIELDS = (
        "angle_id", "headline", "pain_named", "hook_pattern", "meta_angle",
        "offer_type_proposed", "audience_signal_implied", "style_preset_proposed",
    )

    scored: list[dict] = []
    for c in candidates:
        missing = [k for k in REQUIRED_FIELDS if not c.get(k)]
        if missing:
            # Skip malformed candidates rather than raising — the agent's job is
            # to surface the bad ones in notes, not crash the pipeline.
            continue
        s = score_one_angle(
            c,
            recon=recon, corpus=corpus, foundation=foundation,
            research_and_positioning=research_and_positioning,
            business_profile=business_profile,
        )
        composite = _composite(s, weights)
        s_full = dict(s)
        s_full["composite"] = composite
        scored.append({**c, "scores": s_full})

    # Sort by composite DESC, with tiebreak on white_space_fit DESC then angle_id ASC.
    scored.sort(
        key=lambda a: (
            -a["scores"]["composite"],
            -a["scores"]["white_space_fit"],
            a["angle_id"],
        )
    )

    # Assign ranks.
    for i, a in enumerate(scored, start=1):
        a["rank"] = i

    top = scored[:top_n]

    # Counts for the inputs_summary.
    n_reddit = 0
    if corpus and corpus.get("reddit_threads"):
        n_reddit = len(corpus["reddit_threads"])
    n_recon_ads = 0
    n_antis = 0
    n_ws = 0
    if recon:
        n_recon_ads = recon.get("n_extractions", 0) or 0
        if recon.get("competitiveRecon"):
            n_antis = len(recon["competitiveRecon"].get("anti_patterns_to_avoid") or [])
            n_ws = len(recon["competitiveRecon"].get("white_space") or [])

    inputs_summary = {
        "research_corpus_present": bool(corpus),
        "competitive_recon_present": bool(recon),
        "research_foundation_present": bool(foundation),
        "research_and_positioning_present": bool(research_and_positioning),
        "n_reddit_threads": n_reddit,
        "n_competitor_ads_extracted": n_recon_ads,
        "n_anti_patterns_to_avoid": n_antis,
        "n_white_space_claims": n_ws,
    }

    notes_parts: list[str] = []
    if not candidates:
        notes_parts.append("no_candidates_supplied")
    if candidates and not scored:
        notes_parts.append(
            f"all_{len(candidates)}_candidates_dropped_for_missing_required_fields"
        )
    if scored and len(top) < 5:
        notes_parts.append(f"top_angles_count={len(top)} (fewer than 5 viable candidates)")
    if not recon:
        notes_parts.append("competitive_recon_absent — anti_pattern_collision + white_space_fit forced to 0; results are directional only")
    if not corpus or not corpus.get("reddit_threads"):
        if foundation and foundation.get("audience_pain_themes"):
            notes_parts.append("reddit_threads_empty — real_pain_match leans on researchFoundation.audience_pain_themes")
        elif research_and_positioning:
            notes_parts.append("reddit_threads_empty — real_pain_match leans on researchAndPositioning.audienceExcavation.painPoints")
        elif recon and recon.get("competitiveRecon", {}).get("white_space"):
            notes_parts.append("reddit_threads_empty AND foundation_absent — real_pain_match leans on competitiveRecon.white_space.audience signal only")
    if recon and recon.get("n_extractions", 0) > 0 and recon.get("n_extractions", 0) < 10:
        notes_parts.append(
            f"low_recon_sample n={recon.get('n_extractions')} — top_angles ranked as directional, not decisive"
        )

    ideation_body = {
        "window_end": window_end,
        "n_candidates_generated": len(candidates),
        "n_candidates_scored": len(scored),
        "top_angles": top,
        "scoring_weights": {
            "real_pain_match": weights["real_pain_match"],
            "anti_pattern_collision": weights["anti_pattern_collision"],
            "white_space_fit": weights["white_space_fit"],
            "brand_voice_fit": weights["brand_voice_fit"],
        },
        "inputs_summary": inputs_summary,
        "notes": "; ".join(notes_parts),
    }
    if include_all_candidates:
        ideation_body["all_candidates"] = scored

    return {
        "business_id": business_id,
        "cycle_id": cycle_id,
        "ideationReport": ideation_body,
    }
