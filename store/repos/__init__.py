"""Repositories — the market-memory database split by bounded context.

Each repository owns one cohesive family of tables and the SQL over them, and
shares the single :class:`store.db.Database` (one connection, one lock, one WAL
file) so transactional integrity is preserved while no single class knows about
everything. This is the structural fix for the former MarketMemory god object:
adding a new persistence concern means a new repository, never another method on
an omniscient class.
"""

from store.repos.ai_cache import AIResearchCacheRepo
from store.repos.api_credit import ApiCreditRepo
from store.repos.audit import AuditRepo
from store.repos.calibration import CalibrationRepo
from store.repos.capabilities import CapabilitiesRepo
from store.repos.data_requests import DataRequestsRepo
from store.repos.decisions import DecisionsRepo
from store.repos.learnings import LearningsRepo
from store.repos.maintenance import MemoryMaintenanceRepo
from store.repos.markets import MarketsRepo
from store.repos.mlb_matchup import MLBMatchupRepo
from store.repos.mlb_players import MLBPlayerRepo
from store.repos.mlb_thesis import MLBThesisRepo
from store.repos.mlb_ticker_patterns import MLBTickerPatternRepo
from store.repos.output_feed import OutputFeedRepo
from store.repos.players import PlayerHandleRepo
from store.repos.series import SeriesRepo
from store.repos.startup import StartupRepo
from store.repos.suggestions import SuggestionsRepo
from store.repos.system import SystemRepo
from store.repos.titled_tuesday import TitledTuesdayRepo
from store.repos.web_search import WebSearchRepo

__all__ = [
    "AIResearchCacheRepo", "ApiCreditRepo", "AuditRepo", "CalibrationRepo",
    "CapabilitiesRepo", "DataRequestsRepo", "DecisionsRepo", "LearningsRepo",
    "MemoryMaintenanceRepo", "MarketsRepo", "MLBMatchupRepo", "MLBPlayerRepo",
    "MLBThesisRepo", "MLBTickerPatternRepo", "OutputFeedRepo",
    "PlayerHandleRepo", "SeriesRepo", "StartupRepo",
    "SuggestionsRepo", "SystemRepo", "TitledTuesdayRepo", "WebSearchRepo",
]
