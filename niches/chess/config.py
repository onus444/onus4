"""Chess niche configuration. Read via cfg_get only."""


class ChessConfig:
    def __init__(self) -> None:
        # Keywords for matching venue markets to this niche.
        self.market_keywords = [
            "chess", "carlsen", "nakamura", "caruana", "nepomniachtchi",
            "gukesh", "pragg", "firouzja", "candidates", "fide", "grand swiss",
            "titled tuesday", "speed chess",
        ]
        # Display-name fragments → lichess/chess.com usernames. Extend as the
        # roster of market-relevant players grows; unknown players simply make
        # predict() return None (safe skip), never a crash.
        self.player_roster = {
            "carlsen": "DrNykterstein",
            "magnus": "DrNykterstein",
            "nakamura": "Hikaru",
            "hikaru": "Hikaru",
            "caruana": "FabianoCaruana",
            "fabiano": "FabianoCaruana",
            "nepomniachtchi": "lachesisQ",
            "firouzja": "alireza2003",
            "alireza": "alireza2003",
        }
        # Which time control's rating to use when the market doesn't say.
        self.default_time_control = "blitz"
        # Form: weight of recent-results adjustment, in rating points per
        # unit of (recent score − expected score). Kept small; ratings
        # already embed most form signal.
        self.form_rating_points = 60.0
        self.form_games = 20
        # Confidence shrinks as combined rating deviation grows.
        self.high_confidence_rd = 60.0
        self.low_confidence_rd = 200.0
