"""Render a marketing angle into a ready-to-post X post + a Gemini image prompt.

Single responsibility: turn one published angle (a pick) or one settled result (a
receipt) into ``{"x_text", "image_prompt"}`` in the Parlay Bakery voice — pure
string assembly over ``brand.py``'s templates. No angle math, no I/O, no
selection. Deterministic: the same pick always renders the same way (templates
are chosen by a stable seed), so re-runs never churn the copy.
"""

from __future__ import annotations

import json

from niches.mlb.marketing import brand


def render_pick(angle: dict, *, date_ct: str) -> dict:
    """A pick → ``{"x_text", "image_prompt"}``. ``x_text`` is the copy-paste
    tweet; ``image_prompt`` is pasteable straight into Gemini."""
    pick = pick_phrase(angle)
    hook = _hook(angle)
    seed = (date_ct, angle.get("angle_id") or angle.get("player"))
    template = brand.choose(brand.PICK_TEMPLATES, *seed)
    body = template.format(pick=pick, hook=hook).strip()
    x_text = f"{body}\n\n{brand.choose(brand.CTA_LINES, *seed)}"
    return {
        "x_text": x_text,
        "image_prompt": _image_prompt(pick, date_ct, brand.IMAGE_KIND_PICK),
    }


def render_receipt(angle: dict, result: dict, *, date_ct: str) -> dict:
    """A pick + its settled result → the receipt post. The pick reads identically
    to the original, and a miss reads unmistakably as a miss (in voice)."""
    pick = pick_phrase(angle)
    won = bool(result.get("call_hit"))
    seed = (date_ct, angle.get("angle_id") or angle.get("player"), "receipt")
    templates = (brand.RECEIPT_WIN_TEMPLATES if won
                 else brand.RECEIPT_LOSS_TEMPLATES)
    body = brand.choose(templates, *seed).format(
        pick=pick, result=_result_phrase(result)).strip()
    kind = brand.IMAGE_KIND_WIN if won else brand.IMAGE_KIND_LOSS
    headline = f"{pick} — {'CASHED' if won else 'no cash'}"
    return {
        "x_text": body,
        "image_prompt": _image_prompt(headline, date_ct, kind),
        "won": won,
    }


# ------------------------------------------------------------------ helpers
def pick_phrase(angle: dict) -> str:
    """The human pick — 'Gerrit Cole 7+ strikeouts' — from the published row.
    Prefers the angle's own ``line_label``; falls back to side + bet type."""
    player = str(angle.get("player") or "").strip()
    label = str(angle.get("line_label") or "").strip()
    if label:
        return f"{player} {label}".strip()
    side = str(angle.get("side") or "").strip()
    bet = str(angle.get("bet_type_label") or angle.get("market_type") or "").strip()
    line = angle.get("line")
    tail = " ".join(p for p in (side, (str(line) if line is not None else ""), bet)
                    if p)
    return f"{player} {tail}".strip()


def _hook(angle: dict) -> str:
    """One clean reason for the post — the first reasoning bullet, trimmed. Falls
    back to a voice-safe generic so a hook is always present."""
    reasons = _reasons(angle)
    if reasons:
        hook = str(reasons[0]).strip().rstrip(".")
        return hook[:1].lower() + hook[1:] if hook else _generic_hook(angle)
    return _generic_hook(angle)


def _generic_hook(angle: dict) -> str:
    mt = str(angle.get("market_type") or "")
    if mt == "player_strikeouts":
        return "the whiff stuff is real tonight"
    return "the numbers like this one"


def _reasons(angle: dict) -> list:
    if isinstance(angle.get("reasons"), list):
        return angle["reasons"]
    raw = angle.get("reasons_json")
    try:
        return json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []


def _result_phrase(result: dict) -> str:
    """The plain outcome for the receipt — 'final: 8 strikeouts' — from the
    settled result row. Falls back to the graded note when the number's absent."""
    actual = result.get("actual")
    stat = str(result.get("projected_stat") or "").strip()
    if actual is not None and stat:
        return f"final: {_num(actual)} {stat}"
    if actual is not None:
        return f"final: {_num(actual)}"
    note = str(result.get("note") or "").strip()
    return note or "settled"


def _num(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f == int(f) else f"{f:g}"


def _image_prompt(headline: str, date_ct: str, kind: str) -> str:
    theme = brand.theme_for_date(date_ct)
    return brand.IMAGE_PROMPT.format(
        palette=theme["palette"], mascot=brand.MASCOT,
        headline=headline, kind=kind)
