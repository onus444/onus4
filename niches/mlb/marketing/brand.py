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

# Short CTA tags (rotated) — the ONE bit of real info besides the pick: the site.
CTA_LINES = (
    f"{SITE_URL} 🧁",
    f"{SITE_URL} ~nya~",
    f"🔗 {SITE_URL}",
    f"{SITE_URL} uwu",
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

# HOOK lines that LEAD the tweet — the attention grabber, like the high-view MLB
# picks posts ("slate is STACKED", "i pray you see this"). Voice: a MIX of real
# baseball and bakery-kawaii, never all-nonsense, kept varied so the feed never
# looks copy-pasted. Standalone openers (no slot).
HOOK_TEMPLATES = (
    "todays MLB tray is STACKED 🧁",
    "i pray you tail this one 🙏🧁",
    "first pitch soon n this one's fresh outta the oven 🧁",
    "K's on the menu today~ ⚾️🧁",
    "stop scrollin, this angle's piping hot 🔥",
    "todays special, straight from the mound 🧁",
    "this might sound sweet but…",
    "the oven AND the bullpen are heatin up today 🔥🧁",
    "fresh bats, fresher angles 🧁",
    "ok this one's baked juuust right~ ⚾️",
    "you're gonna wanna taste todays slate~ 🧁",
    "warning: dangerously fresh angle incoming 🧁",
    "the lineup card just dropped n so did this~ ⚾️",
    "bases loaded with flavor today 🧁",
)

# Receipt hooks — lead the receipt tweet, win vs miss, still in voice + baseball.
RECEIPT_WIN_HOOKS = (
    "receipts fresh outta the oven 🧾🧁",
    "ding ding 🔔 that one cashed sweet~",
    "another dinger baked to perfection 🧁",
    "how the tray came out today~ 🧾",
    "round the bases n into the oven 🧁",
)
RECEIPT_LOSS_HOOKS = (
    "honest oven, we post 'em all 🧁",
    "some batches burn, we keep bakin~ 🧾",
    "receipts — sweet n sour 🧁",
    "how the tray came out today~ 🧾",
    "swing n a miss, back to the kitchen 🧁",
)

# Little kawaii tail flavors, sprinkled on the last line for variety.
FLAVOR_TAGS = ("nya~", "uwu~", "sugoi~", "teehee~", "ehe~", "mwah~", "≧◡≦")

# Rotating hashtag sets — discovery for a new account, kept varied.
HASHTAG_SETS = (
    "#MLB #GamblingX",
    "#MLB #MLBPicks",
    "#MLB #PlayerProps",
    "#GamblingTwitter #MLB",
    "#MLB #PrizePicks",
    "#MLB #SportsBetting",
    "#MLB #Parlay",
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
