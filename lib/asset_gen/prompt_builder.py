"""
Prompt construction for Flux 2 Pro from visualSpec + imagery_rules + style_preset.

Flux 2 Pro on Replicate does NOT accept a negative_prompt field (verified via
GET /v1/models/black-forest-labs/flux-2-pro — input schema lists only
prompt / aspect_ratio / resolution / output_format / safety_tolerance / seed /
width / height / input_images / output_quality). Therefore every "avoid"
constraint — from variant.visualSpec.avoid AND from
business.brand_voice.imagery_rules.forbidden_in_visuals — must be expressed
compositionally inside the positive prompt.

Strategy (2026-05-14, Session D extension — style_preset axis added):
  1. Lead with the scene description (the IMAGE the model should render).
  2. Append designNotes (palette / lighting cues).
  3. Append the **style_preset frame** — one of 5 fixed clauses. Default
     `editorial_documentary` preserves backward-compat with the 4 sample-
     brand variants rendered before Session D landed.
  4. Append the imagery_rules constraint as a positive-frame instruction
     ("Frame contains only adult men or no people at all") — language Flux
     follows more reliably than negation.
  5. Append the visualSpec.avoid list as a trailing "Avoid:" clause for the
     model's secondary attention pass.

The 5 style_preset values (closed enum — matches schemas/CompetitiveRecon +
IdeationReport vocabulary; the Director picks per variant, the Producer
threads it through):
  - editorial_documentary  → restrained natural-light magazine photography
  - typographic_poster      → bold text-overlay on solid/simple background
  - pov_native              → iPhone / POV / native-feel aesthetic
  - environmental_gritty    → high-contrast real unposed workshop/street/kitchen
  - framework_diagram       → clean diagrammatic sketch/whiteboard, named-framework visual

Stdlib-only. No client identifiers committed.
"""

from __future__ import annotations


# ──────────────────────────────────────────────────────────────────────────
# Style preset frames — one positive-prompt clause per preset.
# Closed enum: must match the 5 values in schemas/CompetitiveRecon.schema.json,
# schemas/IdeationReport.schema.json, and the agent prompts.
# ──────────────────────────────────────────────────────────────────────────

_STYLE_PRESET_FRAMES: dict[str, str] = {
    "editorial_documentary": (
        "Photographic, editorial documentary style. Restrained, adult, "
        "professional palette. Natural light. No motivational typography, "
        "no text overlay on the image. "
        "Composition constraint (D-046): OBJECT-ONLY still life. NO hands, "
        "NO arms, NO body parts, NO people in frame. The objects themselves "
        "are the subject."
    ),
    "typographic_poster": (
        "Bold typographic poster style. Large text overlay rendered crisply "
        "on a solid or minimally-textured background. Text dominates the "
        "composition; any photographic element is supporting, not primary. "
        "Restrained, modern palette — no neon, no rainbow gradients, no "
        "motivational-poster clichés. "
        "Composition constraint (D-046): NO human figures, NO hands, NO "
        "photographic content. The rendered text IS the visual."
    ),
    "pov_native": (
        "iPhone POV / first-person aesthetic. Feels native to a feed — "
        "candid, slightly imperfect framing, natural exposure (not staged "
        "studio lighting). Subject seen from the viewer's vantage rather "
        "than a third-person portrait. No editorial gloss, no motivational "
        "typography. "
        "Composition constraint (D-046): first-person looking OUTWARD at a "
        "scene at room-scale or street-scale (a face across a coffee table, "
        "a person speaking across a room, a window seat on transit). "
        "Specifically NOT a top-down view of the viewer's own hands on a "
        "desk — that is the default Flux pulls to, and it collapses pov_native "
        "back into the hand-only register. Composition must include either a "
        "scene beyond arm's-length OR another person seen from the viewer's "
        "vantage."
    ),
    "environmental_gritty": (
        "Environmental, gritty, high-contrast real-world setting (workshop, "
        "kitchen, street at dawn, office at night). Unposed, candid moment. "
        "Hard light okay; shadows preserved. No editorial sheen, no studio "
        "polish, no motivational typography. "
        "Composition constraint (D-046): ROOM-SCALE or PERSON-SCALE framing. "
        "If a human figure appears, the camera must include enough body to "
        "convey scale — full body, torso, shoulders + back of head — NOT a "
        "close-up hand on a foreground surface. If no human appears, the "
        "frame must read as a wide environmental shot (the room is the "
        "subject), not a tight still-life detail."
    ),
    "framework_diagram": (
        "Clean diagrammatic illustration style — whiteboard sketch, framework "
        "diagram, or boxed-comparison layout. Limited color palette (two to "
        "four colors). Typography is the named framework's title; supporting "
        "elements are simple shapes, arrows, or bullet rows. No photography, "
        "no motivational language. "
        "Composition constraint (D-046): DIAGRAMMATIC ABSTRACT. NO photographic "
        "still life, NO hands holding the diagram, NO desk surface beneath it. "
        "The diagram fills the frame as a flat composition."
    ),
}


# Style presets that REQUIRE a non-empty textOverlay on the visualSpec.
# Used by the Director's compliance check (the agent prompt enforces),
# AND by the prompt builder as a soft assertion in `notes`-via-stderr.
_STYLE_PRESETS_REQUIRING_TEXT = frozenset({"typographic_poster", "framework_diagram"})


def style_preset_frame(style_preset: str) -> str:
    """Return the positive-prompt clause for a style preset.

    Unknown preset → falls back to editorial_documentary (the original Phase-3
    first-slice default), preserving backward-compat with the 4 sample-
    brand variants already in marketing.produced_assets.
    """
    return _STYLE_PRESET_FRAMES.get(
        style_preset or "editorial_documentary",
        _STYLE_PRESET_FRAMES["editorial_documentary"],
    )


def build_flux_prompt(
    visual_spec: dict,
    imagery_rules: dict | None,
    style_preset: str = "editorial_documentary",
) -> str:
    """Return a single positive prompt string for Flux 2 Pro.

    Args:
      visual_spec: variant.visualSpec dict from CreativeBrief.
      imagery_rules: business_profile.brand_voice.imagery_rules dict
          (with forbidden_in_visuals list). None disables rule enforcement.
      style_preset: one of the 5 fixed values. Default `editorial_documentary`
          preserves backward-compat with the 4 samplebrand variants
          rendered before Session D landed. Unknown value falls back to
          `editorial_documentary` (consistent with Director-side validation
          which refuses non-enum values at schema time).
    """
    parts: list[str] = []

    scene = (visual_spec.get("imageOrVideoDescription") or "").strip()
    if scene:
        parts.append(scene)

    notes = (visual_spec.get("designNotes") or "").strip()
    if notes:
        parts.append(notes)

    # The style_preset frame replaces the prior hard-coded
    # "Photographic, editorial documentary..." clause. Backward-compat is
    # preserved by the default param.
    parts.append(style_preset_frame(style_preset))

    # When the style preset requires text overlay AND the visual_spec carries
    # textOverlay copy, surface it inside the prompt so Flux renders the
    # required text. When textOverlay is empty for a text-required preset,
    # the Director-side validation should have refused the variant; the
    # builder still ships a clean prompt (Flux will render typography-style
    # imagery generically without specific copy).
    text_overlay = (visual_spec.get("textOverlay") or "").strip()
    if text_overlay:
        parts.append(f'Rendered text reads exactly: "{text_overlay}".')

    if imagery_rules:
        forbidden = imagery_rules.get("forbidden_in_visuals") or []
        # We re-state the rule in positive-frame language because Flux follows
        # affirmative constraints more reliably than negations.
        if forbidden:
            parts.append(
                "Frame contains only adult men or no people at all. "
                "Absolutely no women of any age, no female children, no female "
                "figures or female-coded clothing or accessories anywhere in "
                "the frame. No identifiable real public figures. No "
                "third-party brand logos or readable trademarks. No portrayal "
                "of any specific named individual."
            )

    avoid = visual_spec.get("avoid") or []
    avoid_clean = [str(a).strip() for a in avoid if str(a).strip()]
    if avoid_clean:
        parts.append("Avoid: " + "; ".join(avoid_clean) + ".")

    return " ".join(parts)
