"""Esports niche configuration. Read via cfg_get only."""


class EsportsConfig:
    def __init__(self) -> None:
        self.market_keywords = [
            "cs2", "counter-strike", "counter strike", "esports", "iem",
            "blast", "esl", "major", "navi", "vitality", "faze", "spirit",
            "mouz", " g2 ",
        ]
        # Display-name fragments → canonical team keys used in match records.
        self.team_roster = {
            "natus vincere": "navi",
            "navi": "navi",
            "vitality": "vitality",
            "faze": "faze",
            "spirit": "spirit",
            "mouz": "mouz",
            "mousesports": "mouz",
            "g2": "g2",
            "heroic": "heroic",
        }
        # Elo fit parameters.
        self.elo_initial = 1500.0
        self.elo_k = 32.0
        # Big-LAN results carry more information than online qualifiers.
        self.elo_tier_weights = {1: 1.2, 2: 1.0, 3: 0.8}
        # Recency: exponential half-life (days) when fitting ratings.
        self.elo_half_life_days = 60.0
        # Form bump, in Elo points per unit (recent score − 0.5).
        self.form_elo_points = 50.0
        self.form_matches = 5
        # Esports outcomes are noisier than chess; cap confidence lower and
        # shrink predictions toward 0.5.
        self.shrink_toward_half = 0.15   # final = 0.5 + (p − 0.5)·(1 − shrink)
        self.max_confidence = 0.7
        self.min_matches_per_team = 4
