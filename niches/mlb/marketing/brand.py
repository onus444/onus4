"""Parlay Bakery brand kit — the marketing voice, in one editable place.

Single responsibility: hold the brand constants the copy renderer reads — name,
handle, CTA, the rotating daily image THEMES, and the pick/receipt post templates
in the kawaii-bakery voice. Pure data + tiny deterministic selectors (theme/
template of the day). No angle data, no I/O — edit this file to re-voice the whole
marketing feed without touching logic.

Voice: an overly-kawaii anime bakery girl who is genuinely sharp about the picks.
Cute, a little funny, clear and confident about the bet — the cuteness never
muddies WHAT the pick is. Minimal emoji (never a wall of them); a stray sparkle
at the end or a tilde~ is plenty. Any 'for fun / entertainment' nod stays in
character, never corporate-disclaimer voice.
"""

from __future__ import annotations

NAME = "Parlay Bakery"
HANDLE = "@parlaybakery"
SITE_URL = "parlaybakery.app"

# CTA lines (rotated) — all drive to the site, in voice.
CTA_LINES = (
    f"full card's fresh at {SITE_URL} ~",
    f"unlock the game at {SITE_URL} 🧁",
    f"come grab the whole tray → {SITE_URL}",
    f"the rest is baking at {SITE_URL} ~",
)

# In-character 'for entertainment' nods (used sparingly, NOT every post).
ENTERTAINMENT_NODS = (
    "baked for fun, always bet sweet~",
    "for funsies, never your rent money 🧁",
    "sprinkles, not the mortgage ~",
)

# Rotating daily image THEMES. One is chosen per date, so a day's picks AND its
# night receipts share a look. Each is a palette/vibe the Gemini prompt drops in.
THEMES = (
    {"key": "signature_pink",
     "palette": "the signature Parlay Bakery look: hot pink, blush, and cream, "
                "soft pastel bakery lighting"},
    {"key": "summer_sorbet",
     "palette": "a bright summer sorbet palette: peach, mint, and sky blue with "
                "sunny highlights"},
    {"key": "midnight_neon",
     "palette": "a playful midnight-bakery palette: deep plum and navy with neon "
                "pink and cyan glow"},
    {"key": "retro_diner",
     "palette": "a retro-diner bakery palette: cherry red, cream, and teal with "
                "checkerboard accents"},
    {"key": "matcha_cafe",
     "palette": "a cozy matcha-cafe palette: soft green, oat cream, and warm "
                "wood tones"},
)

# The mascot, described once so every image is the same character.
MASCOT = ("a cheerful kawaii anime pastry-chef mascot girl with long brown hair, "
          "a pink hair-bow, and a frilly black-and-white baker's apron, winking")

# Pick post templates (X-friendly, in voice). Slots: {pick}, {hook}, {cta}.
# {pick} is 'Player line' (e.g. 'Gerrit Cole 7+ Ks'); {hook} is one clean reason.
PICK_TEMPLATES = (
    "fresh out the oven~ {pick}. {hook} 🧁",
    "today's special: {pick}. {hook}",
    "ooh this one's baked just right~ {pick}. {hook}",
    "{pick}. {hook} the oven's hot on this one ~",
    "calling it early: {pick}. {hook}",
)

# Receipt templates — the pick must be unmistakably the SAME one, and a miss must
# read clearly as a miss (in voice). Slots: {pick}, {result}, {cta}.
RECEIPT_WIN_TEMPLATES = (
    "receipt time~ {pick} — {result} ✓ cashed. another one baked to perfection 🧁",
    "ding! 🔔 {pick} — {result} ✓ that's a win, sweet as ever~",
    "{pick} — {result} ✓ cashed. fresh batch, no crumbs left ~",
)
RECEIPT_LOSS_TEMPLATES = (
    "receipt time~ {pick} — {result} ✗ didn't cash. some cakes fall, we keep "
    "baking. onto tomorrow~",
    "oof, {pick} — {result} ✗ this one burned a lil. honest oven, we post 'em all ~",
    "{pick} — {result} ✗ no cash today. we show every receipt, sweet and sour 🧁",
)

# The Gemini image-prompt skeleton. Slots: {palette}, {mascot}, {headline}, {kind}.
IMAGE_PROMPT = (
    "Cute kawaii bakery-themed sports promo graphic in {palette}. {mascot}, "
    "presenting a baseball-shaped pastry on a tray. Bold, clean, high-contrast "
    "title text reading \"{headline}\". Playful '{NAME}' branding, social-media "
    "square (1:1) format, wholesome and fun, no real sportsbook or gambling logos. "
    "{kind}"
).replace("{NAME}", NAME)

IMAGE_KIND_PICK = "Exciting, appetizing 'daily special' energy."
IMAGE_KIND_WIN = "Celebratory 'it cashed' energy: confetti sprinkles, a gold star."
IMAGE_KIND_LOSS = ("Humble but still cute 'we post every receipt' energy: a "
                   "slightly deflated souffle, warm and honest, not sad.")


def theme_for_date(date_ct: str) -> dict:
    """The image theme for a CT date — deterministic, so a day's picks and its
    night receipts render in the same look."""
    return THEMES[_seed(date_ct) % len(THEMES)]


def choose(seq, *seeds) -> str:
    """Deterministically pick one item from ``seq`` for the given seeds, so a
    given pick always renders with the same template (stable across re-runs)."""
    return seq[_seed(*seeds) % len(seq)]


def _seed(*parts) -> int:
    return sum(ord(ch) for ch in "|".join(str(p) for p in parts))
