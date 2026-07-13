"""Basketball — the league-parameterized props sport package (WNBA first).

One package serves every basketball league: everything is built against a
``LeagueSpec`` (ESPN sport/league path, Odds-API source name, market-type
namespace), so the NBA later is one more spec + its own ledgers — not a copy.
The quant/grading/pricing machinery comes from ``props_core``; this package
owns only what is basketball: the data substrate (rosters, box scores, game
logs, minutes, pace/defense, usage), the prop models, and the niche wiring.
"""
