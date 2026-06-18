"""Learning algorithms — the logic that turns settled outcomes into structured
knowledge. This package owns *how* a learning is derived; ``store/`` owns only
how a learning is persisted. Keeping the two apart is what stops the storage
layer from re-accreting business logic (the SRP boundary the MarketMemory
breakup was about)."""

from learning.extraction import LearningExtractor

__all__ = ["LearningExtractor"]
