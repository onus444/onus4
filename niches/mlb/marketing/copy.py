"""Render the marketing thread — the OPENER (a hero hook post + one mascot image
prompt) and the reply posts (each angle / each receipt, text only).

Single responsibility: pure string assembly over ``brand.py``'s templates in the
Parlay Bakery voice — no angle math, no I/O, no selection. Deterministic: the
same input always renders the same way (templates chosen by a stable seed).

Shape of a day's thread: ONE opener (the strong hook + the only image, the OC
mascots in front of a board listing the real angles), then the picks as replies.
Receipts mirror it: one receipts opener, then the graded results as replies.
"""

from __future__ import annotations

from niches.mlb.marketing import brand


def render_opener(picks: list, *, date_ct: str) -> dict:
    """The thread-STARTER for the picks: a strong hook teasing ``n`` angles across
    ``g`` games, plus the ONE image prompt — the OC mascots with a branded
    'the type of clear angles you can expect' tagline board (not the angle list).
    ``{"x_text", "image_prompt"}``."""
    mt = _batch_market_type(picks)
    hook = brand.choose(brand.opener_hooks_for(mt), date_ct, "opener")
    cta = brand.choose(brand.CTA_LINES, date_ct, "opener_cta")
    tags = brand.choose(brand.hashtag_sets_for(mt), date_ct, "opener_tags")
    return {
        "x_text": f"{hook}\n\n{cta} {tags}",
        "image_prompt": _opener_image(picks, date_ct, brand.OPENER_SCENES,
                                      brand.opener_taglines_for(mt), "opener"),
    }


def render_receipts_opener(picks: list, *, date_ct: str) -> dict:
    """The thread-starter for the receipts: an honest hook + the mascots with a
    'the honest receipts you can expect' tagline board (results grade in the
    replies)."""
    mt = _batch_market_type(picks)
    hook = brand.choose(brand.RECEIPT_OPENER_HOOKS, date_ct, "ropener")
    cta = brand.choose(brand.CTA_LINES, date_ct, "ropener_cta")
    tags = brand.choose(brand.hashtag_sets_for(mt), date_ct, "ropener_tags")
    return {
        "x_text": f"{hook}\n\n{cta} {tags}",
        "image_prompt": _opener_image(picks, date_ct, brand.RECEIPT_OPENER_SCENES,
                                      brand.RECEIPT_TAGLINES, "ropener"),
    }


def render_pick(angle: dict, *, date_ct: str, index: int, total: int) -> dict:
    """A reply post for one pick: a HOOK, then the clear side-aware pick, then the
    CTA, then a tail with the ``index/total`` number (so its receipt matches) +
    hashtags. Every rotating piece is seeded by ``index`` too, so each reply reads
    a little different. Text only — the thread's one image is on the opener."""
    pick = pick_phrase(angle)
    key = angle.get("angle_id") or angle.get("player")
    hook = brand.choose(brand.hook_templates_for(angle.get("market_type")),
                        date_ct, key, index, "hook")
    cta = brand.choose(brand.CTA_LINES, date_ct, key, index, "cta")
    tail = _tail(f"🧁 angle {index}/{total}", angle.get("market_type"),
                 date_ct, key, index)
    body = "\n".join(p for p in (pick, _edge_line(angle), _game_line(angle)) if p)
    return {"x_text": f"{hook}\n\n{body}\n\n{cta}\n{tail}"}


def render_receipt(angle: dict, result: dict, *, date_ct: str,
                   index: int, total: int) -> dict:
    """A reply post for one settled pick: a win/miss HOOK, the same side-aware
    pick with its actual result and a clear ✓/✗, then the SAME ``index/total``
    the pick carried (so a viewer matches 'angle 3/12' to 'receipt 3/12'). A miss
    reads unmistakably as a miss. Text only."""
    pick = pick_phrase(angle)
    won = bool(result.get("call_hit"))
    key = angle.get("angle_id") or angle.get("player")
    mt = angle.get("market_type")
    hooks = (brand.receipt_win_hooks_for(mt) if won
             else brand.receipt_loss_hooks_for(mt))
    hook = brand.choose(hooks, date_ct, key, index, "rhook")
    mark = "✓ cashed" if won else "✗ no cash"
    tail = _tail(f"🧾 receipt {index}/{total}", angle.get("market_type"),
                 date_ct, key, index)
    line = f"{pick} → {_result_phrase(result)} {mark}"
    body = "\n".join(p for p in (line, _game_line(angle)) if p)
    return {"x_text": f"{hook}\n\n{body}\n\n{tail}", "won": won}


def _edge_line(angle: dict) -> str:
    """The honest-odds line under a pick — the SAME numbers the site's prime
    angle shows, in-voice: our calibrated win %, the fair price, the book's
    price, and a value nod when the offered price pays over fair. Empty for an
    unpriced angle (nothing honest to claim), so older/lean cards are unchanged."""
    p = angle.get("calibrated_prob")
    if p is None:
        return ""
    try:
        pct = round(float(p) * 100)
    except (TypeError, ValueError):
        return ""
    parts = [f"we make it {pct}%"]
    fair = angle.get("fair_american")
    if fair is not None:
        parts.append(f"fair {_american(fair)}")
    book = angle.get("book_american")
    if book is not None:
        chunk = f"books {_american(book)}"
        ev = angle.get("ev_pct_offered")
        try:
            if ev is not None and float(ev) > 0:
                chunk += " → value our side~"
        except (TypeError, ValueError):
            pass
        parts.append(chunk)
    return "📊 " + " · ".join(parts)


def _american(odds) -> str:
    """American odds with the sign always shown ('-150' / '+120')."""
    try:
        return f"{int(odds):+d}"
    except (TypeError, ValueError):
        return ""


def _game_line(angle: dict) -> str:
    """The one-line 'what game is this' under a reply's angle — the matchup, so a
    reader knows the game without leaving the tweet. Empty when teams are absent.
    The ball emoji follows the sport (basketball types are namespaced)."""
    away = str(angle.get("away_team") or "").strip()
    home = str(angle.get("home_team") or "").strip()
    if not (away and home):
        return ""
    ball = "🏀" if str(angle.get("market_type") or "").startswith(
        ("wnba_", "nba_")) else "⚾️"
    return f"{ball} {away} @ {home}"


def _tail(number: str, market_type, *seed) -> str:
    """The last line: the batch number + a kawaii flavor + a rotating hashtag set
    (the pick's SPORT's sets), each seeded independently so the tail varies pick
    to pick."""
    flavor = brand.choose(brand.FLAVOR_TAGS, *seed, "flavor")
    tags = brand.choose(brand.hashtag_sets_for(market_type), *seed, "tags")
    return f"{number} {flavor} {tags}"


# ------------------------------------------------------------------ helpers
def _batch_market_type(picks: list):
    """The market type representing a batch's sport — the first pick that has
    one. A marketing batch is single-sport (marketing runs per niche), so this
    is enough to pick the sport's opener hooks / taglines / hashtags. None →
    the MLB defaults, so nothing changes for an empty or MLB batch."""
    for p in picks or []:
        mt = p.get("market_type")
        if mt:
            return mt
    return None


def pick_phrase(angle: dict) -> str:
    """The human pick — 'Gerrit Cole 7+ strikeouts', 'Logan Webb under 5.5
    strikeouts' — from the published row, SIDE-AWARE. The stored ``line_label``
    is the market's side-agnostic line ('over 5.5 K'); our call must state the
    side we actually took, so a fade (side=NO) reads as the under it is. Goes
    through ``prop_call_label``, the one side-aware formatter."""
    from niches.mlb.labels import prop_call_label
    player = str(angle.get("player") or "").strip()
    side = str(angle.get("side") or "").strip()
    line = angle.get("line")
    label = str(angle.get("line_label") or "").strip()
    if side.upper() in ("NO", "UNDER"):         # a fade must read as the under
        if line is not None:
            call = prop_call_label(side, line, angle.get("threshold_mode"),
                                   _stat_noun(angle.get("market_type")))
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


def _stat_noun(market_type) -> str:
    """The stat noun for ANY sport's market type — MLB's map first, then the
    basketball labels for the namespaced types. The one cross-sport dispatch in
    marketing, kept here so copy stays a single renderer for the channel."""
    mt = str(market_type or "")
    from niches.mlb.labels import prop_stat_noun
    noun = prop_stat_noun(mt)
    if noun:
        return noun
    if mt.startswith("wnba_"):
        from niches.basketball.labels import BasketballLabels
        from niches.basketball.league import WNBA
        return BasketballLabels(WNBA).stat_noun(mt)
    return ""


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


def _opener_image(picks: list, date_ct: str, scenes, taglines,
                  salt: str) -> str:
    """The ONE hero image prompt for a thread opener: the day's OC mascot(s) in a
    varied scene, presenting a board that reads a branded VALUE-PROP tagline (the
    'type of clear angles you can expect' message) — plus one clean sample angle
    card as an illustration of the format, NOT the full angle list. Text is
    rendered by GPT image gen (handles it well), so the tagline appears verbatim.
    Deterministic per date, so re-runs don't churn the art."""
    mascots = brand.mascots_for_date(date_ct)
    who = (f"A single kawaii anime maid mascot — {mascots[0]}"
           if len(mascots) == 1
           else f"Two kawaii anime maid mascots side by side — LEFT: {mascots[0]}; "
                f"RIGHT: {mascots[1]}")
    palette = brand.theme_for_date(date_ct)["palette"]
    scene = brand.choose(scenes, date_ct, salt, "scene")
    tagline = brand.choose(taglines, date_ct, salt, "tagline")
    sample = next((pick_phrase(p) for p in (picks or []) if p.get("player")), "")
    example = (f" A single neat sample angle card beside them reads "
               f"\"{sample}\" to show the clean format." if sample else "")
    return (
        f"{who}. {brand.MASCOT_STYLE}. Palette: {palette}. They are {scene} that "
        f"reads, in big bold clean hand-lettered text: \"{tagline}\".{example} "
        f"Playful '{brand.NAME}' branding, social-media 1:1 square, legible text, "
        "wholesome and fun, no real sportsbook or gambling logos.")
