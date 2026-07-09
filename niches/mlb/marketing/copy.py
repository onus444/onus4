"""Render a marketing angle into a ready-to-post X post + a Gemini image prompt.

Single responsibility: turn one published angle (a pick) or one settled result (a
receipt) into ``{"x_text", "image_prompt"}`` in the Parlay Bakery voice — pure
string assembly over ``brand.py``'s templates. No angle math, no I/O, no
selection. Deterministic: the same pick always renders the same way (templates
are chosen by a stable seed), so re-runs never churn the copy.
"""

from __future__ import annotations

from niches.mlb.marketing import brand


def render_pick(angle: dict, *, date_ct: str, index: int, total: int) -> dict:
    """A pick → ``{"x_text", "image_prompt"}``. ``x_text`` is the copy-paste
    tweet, led with its ``index/total`` batch number so it reads on Twitter and
    its receipt can match it later; ``image_prompt`` is pasteable into Gemini."""
    pick = pick_phrase(angle)
    seed = (date_ct, angle.get("angle_id") or angle.get("player"))
    body = brand.choose(brand.PICK_TEMPLATES, *seed).format(pick=pick).strip()
    cta = brand.choose(brand.CTA_LINES, *seed)
    x_text = f"{index}/{total} {body} {cta}".strip()
    return {
        "x_text": x_text,
        "image_prompt": _image_prompt(pick, date_ct, brand.IMAGE_KIND_PICK),
    }


def render_receipt(angle: dict, result: dict, *, date_ct: str,
                   index: int, total: int) -> dict:
    """A pick + its settled result → the receipt post, led with the SAME
    ``index/total`` the pick carried (so a Twitter viewer matches 'Angle 3/12' to
    'Receipt 3/12'). The pick reads identically; a miss reads unmistakably as a
    miss (in voice)."""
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
        "x_text": f"{index}/{total} 🧾 {body}".strip(),
        "image_prompt": _image_prompt(headline, date_ct, kind),
        "won": won,
    }


# ------------------------------------------------------------------ helpers
def pick_phrase(angle: dict) -> str:
    """The human pick — 'Gerrit Cole 7+ strikeouts', 'Logan Webb under 5.5
    strikeouts' — from the published row, SIDE-AWARE. The stored ``line_label``
    is the market's side-agnostic line ('over 5.5 K'); our call must state the
    side we actually took, so a fade (side=NO) reads as the under it is. Goes
    through ``prop_call_label``, the one side-aware formatter."""
    from niches.mlb.labels import prop_call_label, prop_stat_noun
    player = str(angle.get("player") or "").strip()
    side = str(angle.get("side") or "").strip()
    line = angle.get("line")
    label = str(angle.get("line_label") or "").strip()
    if side.upper() in ("NO", "UNDER"):         # a fade must read as the under
        if line is not None:
            call = prop_call_label(side, line, angle.get("threshold_mode"),
                                   prop_stat_noun(angle.get("market_type")))
            return f"{player} {call}".strip()
        if label:                                # no line stored — flip the label
            label = (label.replace("over ", "under ", 1)
                     if label.startswith("over ") else f"under: {label}")
            return f"{player} {label}".strip()
    elif label:                                  # a back: the market label IS the call
        return f"{player} {label}".strip()
    bet = str(angle.get("bet_type_label") or angle.get("market_type") or "").strip()
    tail = " ".join(p for p in (side, (str(line) if line is not None else ""),
                                bet) if p)
    return f"{player} {tail}".strip()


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
