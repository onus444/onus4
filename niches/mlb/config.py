"""MLB niche configuration. Read via cfg_get only."""


class MLBConfig:
    def __init__(self) -> None:
        # Title/category keywords for the legacy match_market() fallback scan
        # (discovery is ticker-driven; this is only the no-catalog safety net).
        self.market_keywords = [
            "mlb", "baseball", "world series", "yankees", "dodgers",
            "red sox", "braves", "astros",
        ]
        # How far ahead to pull the schedule when looking up probable pitchers.
        self.schedule_lookahead_days = 10
        # Minimum games played per team before the season-strength component is
        # trusted at full weight (sample-size confidence input).
        self.min_games_played = 20
