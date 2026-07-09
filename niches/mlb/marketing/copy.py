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
    tweet in the popular-post shape: a HOOK first (not a number), then the clear
    side-aware pick, then the CTA, then a small tail with the ``index/total``
    batch number (so its receipt can match it) + hashtags. Every rotating piece
    is seeded by ``index`` too, so each pick in a batch reads a little different.
    ``image_prompt`` is pasteable into Gemini."""
    pick = pick_phrase(angle)
    key = angle.get("angle_id") or angle.get("player")
    hook = brand.choose(brand.HOOK_TEMPLATES, date_ct, key, index, "hook")
    cta = brand.choose(brand.CTA_LINES, date_ct, key, index, "cta")
    tail = _tail(f"🧁 angle {index}/{total}", date_ct, key, index)
    x_text = f"{hook}\n\n{pick}\n\n{cta}\n{tail}"
    return {
        "x_text": x_text,
        "image_prompt": _image_prompt(pick, date_ct, brand.IMAGE_KIND_PICK),
    }


def render_receipt(angle: dict, result: dict, *, date_ct: str,
                   index: int, total: int) -> dict:
    """A pick + its settled result → the receipt post: a win/miss HOOK, then the
    same side-aware pick with its actual result and a clear ✓/✗, then the SAME
    ``index/total`` number the pick carried (so a viewer matches 'angle 3/12' to
    'receipt 3/12'). A miss reads unmistakably as a miss."""
    pick = pick_phrase(angle)
    won = bool(result.get("call_hit"))
    key = angle.get("angle_id") or angle.get("player")
    hooks = brand.RECEIPT_WIN_HOOKS if won else brand.RECEIPT_LOSS_HOOKS
    hook = brand.choose(hooks, date_ct, key, index, "rhook")
    mark = "✓ cashed" if won else "✗ no cash"
    tail = _tail(f"🧾 receipt {index}/{total}", date_ct, key, index)
    x_text = f"{hook}\n\n{pick} → {_result_phrase(result)} {mark}\n\n{tail}"
    kind = brand.IMAGE_KIND_WIN if won else brand.IMAGE_KIND_LOSS
    headline = f"{pick} — {'CASHED' if won else 'no cash'}"
    return {
        "x_text": x_text,
        "image_prompt": _image_prompt(headline, date_ct, kind),
        "won": won,
    }


def _tail(number: str, *seed) -> str:
    """The last line: the batch number + a kawaii flavor + a rotating hashtag set,
    each seeded independently so the tail varies pick to pick."""
    flavor = brand.choose(brand.FLAVOR_TAGS, *seed, "flavor")
    tags = brand.choose(brand.HASHTAG_SETS, *seed, "tags")
    return f"{number} {flavor} {tags}"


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
    """The plain outcome for the receipt — '8 strikeouts' — from the settled
    result row. Falls back to the graded note when the number's absent."""
    actual = result.get("actual")
    stat = str(result.get("projected_stat") or "").strip()
    if actual is not None and stat:
        return f"{_num(actual)} {stat}"
    if actual is not None:
        return f"{_num(actual)}"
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
