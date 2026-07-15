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

# The OC mascots — described ONCE, verbatim, so every generated image renders the
# SAME two characters. Coco and Matcha share a maid-dress silhouette; hair, eyes,
# bow color and skin tone are what tell them apart. Edit here to restyle the OCs.
COCO = ("Coco — chestnut-brown wavy hair in a high side ponytail with a pink "
        "ribbon bow, large warm brown eyes, fair skin, warm friendly smile, a "
        "white frilled maid headband with a pink bow, a black-and-white maid "
        "dress with a pink bow at the collar, white puffed sleeves and a lavender "
        "undershirt collar")
MATCHA = ("Matcha — bright powder-blue hair in low twin-tails with blue ribbons, "
          "large green eyes, warm tan skin, calm smile, a white frilled maid "
          "headband with a blue bow, a black-and-white maid dress with a blue bow "
          "at the collar, white puffed sleeves and a lavender undershirt collar")
# The shared look, appended to every mascot scene so the silhouette stays on-model.
MASCOT_STYLE = ("Same maid-dress silhouette (black bodice, white collar and sleeve "
                "trim, frilled headband), consistent character designs, warm "
                "pastel bakery setting with pastries on the shelves behind them")


def mascots_for_date(date_ct: str) -> list[str]:
    """The OC(s) featured on a date's opener image — rotates Coco solo / Matcha
    solo / both, so the hero art varies day to day but stays on-model. A day's
    picks-opener and its receipts-opener use the same cast (shared seed)."""
    pick = _seed(date_ct, "mascots") % 3
    return [COCO] if pick == 0 else [MATCHA] if pick == 1 else [COCO, MATCHA]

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

# Basketball (WNBA/NBA) pick hooks — the SAME voice, hoops language instead of
# baseball, so a WNBA thread never reads as MLB (see ``hook_templates_for``).
HOOK_TEMPLATES_WNBA = (
    "todays WNBA tray is STACKED 🧁",
    "i pray you tail this one 🙏🧁",
    "tip-off soon n this one's fresh outta the oven 🧁",
    "buckets on the menu today~ 🏀🧁",
    "stop scrollin, this angle's piping hot 🔥",
    "todays special, straight off the hardwood 🧁",
    "this might sound sweet but…",
    "the oven's heatin up n so's this slate 🔥🧁",
    "fresh legs, fresher angles 🧁",
    "ok this one's baked juuust right~ 🏀",
    "you're gonna wanna taste todays slate~ 🧁",
    "warning: dangerously fresh angle incoming 🧁",
    "the injury report dropped n so did this~ 🏀",
    "todays board is loaded with flavor 🧁",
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
# Basketball receipt hooks — hoops language for the same honest-receipt voice.
RECEIPT_WIN_HOOKS_WNBA = (
    "receipts fresh outta the oven 🧾🧁",
    "ding ding 🔔 that one cashed sweet~",
    "another bucket baked to perfection 🧁",
    "how the tray came out today~ 🧾",
    "nothin but net n into the oven 🧁",
)
RECEIPT_LOSS_HOOKS_WNBA = (
    "honest oven, we post 'em all 🧁",
    "some batches burn, we keep bakin~ 🧾",
    "receipts — sweet n sour 🧁",
    "how the tray came out today~ 🧾",
    "front rim n a miss, back to the kitchen 🧁",
)

# Posted ONCE at the send hour when the day's angles aren't ready yet (games are
# later, so nothing's baked) — so the channel is never just silent. The real
# batch still drops on its own once angles publish.
STATUS_NOTES = (
    "🧁 **Parlay Bakery** — oven's still warming~\n\ntodays angles bake up as "
    "first pitch nears (games are later today), so the fresh batch drops this "
    "afternoon. hang tight~ 🧁",
    "🧁 morning~ the oven's pre-heating\n\nno angles just yet — they firm up "
    "closer to game time. todays batch is comin later this afternoon, promise 🧁",
    "🧁 **Parlay Bakery** — quiet kitchen for now~\n\ntodays first pitch is "
    "later, so the angles aren't baked yet. the batch drops this afternoon as "
    "games near first pitch 🧁",
)

# Little kawaii tail flavors, sprinkled on the last line for variety.
FLAVOR_TAGS = ("nya~", "uwu~", "sugoi~", "teehee~", "ehe~", "mwah~", "≧◡≦")

# Rotating hashtag sets — discovery for a new account, kept varied.
# Basketball picks rotate their own sets (see ``hashtag_sets_for``).
HASHTAG_SETS_WNBA = (
    "#WNBA #WNBAPicks",
    "#WNBA #PlayerProps",
    "#WNBA #GamblingTwitter",
    "#WNBA #PrizePicks",
    "#WNBA #SportsBetting",
)
HASHTAG_SETS = (
    "#MLB #GamblingX",
    "#MLB #MLBPicks",
    "#MLB #PlayerProps",
    "#GamblingTwitter #MLB",
    "#MLB #PrizePicks",
    "#MLB #SportsBetting",
    "#MLB #Parlay",
)

# --- The thread OPENER: the one hero post that leads the day's thread ----------
# Opener tweet hooks — a strong thread-starter. NO counts (the operator may post
# any subset of the batch; the reply numbering like '3/12' signals there's more
# on the site), just a hook + "it's in the thread".
OPENER_HOOKS = (
    "todays fresh batch is OUT the oven ⚾️🧁\n\ndata-baked MLB angles droppin all "
    "thread — tap through 👇",
    "i pray you see this one 🙏🧁\n\nfresh MLB angles today, all baked with data — "
    "full thread below 👇",
    "the tray is STACKED today 🧁⚾️\n\nMLB player-prop angles in the thread — tap "
    "through for the picks 👇",
    "MLB slate is cookin today 🧁\n\nevery angle's droppin in the thread, lets "
    "eat~ 👇",
    "morning! todays specials are ready ⚾️🧁\n\ndata-baked angles all thread — "
    "scroll for the picks 👇",
)
# Basketball opener hooks — the same thread-starter, WNBA/hoops branded so the
# WNBA channel's opener never says MLB (see ``opener_hooks_for``).
OPENER_HOOKS_WNBA = (
    "todays fresh batch is OUT the oven 🏀🧁\n\ndata-baked WNBA angles droppin all "
    "thread — tap through 👇",
    "i pray you see this one 🙏🧁\n\nfresh WNBA angles today, all baked with data — "
    "full thread below 👇",
    "the tray is STACKED today 🧁🏀\n\nWNBA player-prop angles in the thread — tap "
    "through for the picks 👇",
    "WNBA slate is cookin today 🧁\n\nevery angle's droppin in the thread, lets "
    "eat~ 👇",
    "morning! todays specials are ready 🏀🧁\n\ndata-baked angles all thread — "
    "scroll for the picks 👇",
)

# Receipt-thread opener hooks — honest, still hooky, NO counts.
RECEIPT_OPENER_HOOKS = (
    "receipts are OUT the oven, sweet n honest 🧾🧁\n\nhow todays angles baked — "
    "results all thread 👇 (we post the misses too~)",
    "results are in~ 🧾\n\nhow the tray came out today — full receipts in the "
    "thread 👇 honest oven, we show em all",
    "ding ding 🔔 receipts time\n\nevery angle graded, wins AND misses, right in "
    "the thread 👇🧁",
)

# The OPENER image is a branded VALUE-PROP hero (the mascots + a big legible
# tagline), NOT a list of the day's angles. These are the ways the mascots + the
# tagline board are staged (varied). Text is rendered by GPT image gen, which
# handles it well, so the tagline appears verbatim.
OPENER_SCENES = (
    "proudly holding up a big pastel bakery sign / chalkboard",
    "standing behind a bakery counter beside a large cute display board",
    "presenting a hand-lettered bakery menu board between them",
    "gesturing to a big pastel signboard on an easel",
)
RECEIPT_OPENER_SCENES = OPENER_SCENES

# The tagline the opener image board reads (rendered as text). Rotated, on-brand.
OPENER_TAGLINES = (
    "THE TYPE OF CLEAR MLB ANGLES YOU CAN EXPECT",
    "CLEAR, DATA-BAKED MLB ANGLES — EVERY DAY",
    "THIS IS THE KIND OF ANGLE YOU'LL GET DAILY",
)
# The basketball opener-image tagline — so the WNBA hero image reads WNBA, never
# MLB (see ``opener_taglines_for``).
OPENER_TAGLINES_WNBA = (
    "THE TYPE OF CLEAR WNBA ANGLES YOU CAN EXPECT",
    "CLEAR, DATA-BAKED WNBA ANGLES — EVERY DAY",
    "THIS IS THE KIND OF ANGLE YOU'LL GET DAILY",
)
RECEIPT_TAGLINES = (
    "REAL RESULTS — WINS AND MISSES, EVERY DAY",
    "THE HONEST RECEIPTS YOU CAN EXPECT",
    "WE GRADE EVERY ANGLE — WIN OR LOSE",
)


def _is_basketball(market_type) -> bool:
    """Whether a market type is a basketball (WNBA/NBA) prop — the one namespace
    test every sport-aware brand selector shares, so the WNBA thread speaks
    hoops end to end (opener, picks, receipts, hashtags) and never MLB."""
    return str(market_type or "").startswith(("wnba_", "nba_"))


def hashtag_sets_for(market_type) -> tuple:
    """The hashtag rotation for a pick's sport, keyed off the market-type
    namespace (basketball types are prefixed)."""
    return HASHTAG_SETS_WNBA if _is_basketball(market_type) else HASHTAG_SETS


def opener_hooks_for(market_type) -> tuple:
    """The thread-opener hooks for a batch's sport (WNBA vs MLB)."""
    return OPENER_HOOKS_WNBA if _is_basketball(market_type) else OPENER_HOOKS


def opener_taglines_for(market_type) -> tuple:
    """The opener-image tagline set for a batch's sport."""
    return (OPENER_TAGLINES_WNBA if _is_basketball(market_type)
            else OPENER_TAGLINES)


def hook_templates_for(market_type) -> tuple:
    """The per-pick reply hooks for a pick's sport."""
    return HOOK_TEMPLATES_WNBA if _is_basketball(market_type) else HOOK_TEMPLATES


def receipt_win_hooks_for(market_type) -> tuple:
    return RECEIPT_WIN_HOOKS_WNBA if _is_basketball(market_type) \
        else RECEIPT_WIN_HOOKS


def receipt_loss_hooks_for(market_type) -> tuple:
    return RECEIPT_LOSS_HOOKS_WNBA if _is_basketball(market_type) \
        else RECEIPT_LOSS_HOOKS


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
