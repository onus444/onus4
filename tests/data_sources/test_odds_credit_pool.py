"""Two Odds API keys, spent in a deliberate order.

The provider grants 500 free credits a month on a separate key alongside a
paid plan, and unspent free credits are simply gone at the rollover. So the
free key goes first — use-it-or-lose-it before use-it-or-keep-it — and the
paid allowance lasts longer at no cost to anything.

The thing that must NOT happen is the two sharing a counter: that would
either refuse calls the free key could still afford, or overspend the paid
one. A counter that doesn't match the allowance it guards is worse than none.
"""

from data_sources.odds_credit_pool import CreditPool, KeyTier
from store.market_memory import MarketMemory

FREE = KeyTier(meter="the_odds_api_free", key="FREEKEY", budget=10)
PAID = KeyTier(meter="the_odds_api", key="PAIDKEY", budget=100)


def _pool(*tiers, memory=None):
    return CreditPool(list(tiers), memory=memory)


def test_the_free_key_is_spent_before_the_paid_one():
    pool = _pool(FREE, PAID)
    assert pool.select(1).key == "FREEKEY"


def test_the_paid_key_takes_over_only_once_the_free_one_is_exhausted():
    pool = _pool(FREE, PAID)
    for _ in range(10):
        pool.record(pool.select(1), 1)
    assert pool.select(1).key == "PAIDKEY"
    # …and the free counter didn't touch the paid one.
    by_meter = {s["meter"]: s for s in pool.snapshot()}
    assert by_meter["the_odds_api_free"]["remaining"] == 0
    assert by_meter["the_odds_api"]["remaining"] == 100


def test_a_call_too_big_for_the_free_remainder_falls_to_the_paid_key():
    """Allowances aren't split across keys — one call, one key. With 3 free
    credits left, a 5-credit call is paid for by the paid key rather than
    overdrawing the free one."""
    pool = _pool(FREE, PAID)
    pool.record(FREE, 7)
    assert pool.select(5).key == "PAIDKEY"
    assert pool.select(3).key == "FREEKEY"      # still fine for a smaller one


def test_everything_spent_selects_nothing_rather_than_overdrawing():
    pool = _pool(FREE, PAID)
    pool.record(FREE, 10)
    pool.record(PAID, 100)
    assert pool.select(1) is None
    assert pool.remaining() == 0


def test_one_key_alone_behaves_exactly_as_before():
    """Adding the free tier must be optional — an unset free key leaves the
    source working exactly as it did with a single key."""
    pool = _pool(PAID)
    assert pool.has_key and pool.select(1).key == "PAIDKEY"
    assert pool.budget() == 100
    # A tier with no key, or no budget, is not a tier.
    assert not _pool(KeyTier("x", "", 500)).has_key
    assert not _pool(KeyTier("x", "KEY", 0)).has_key
    assert _pool().select(1) is None


def test_the_counters_are_durable_and_kept_apart(tmp_path):
    """Each key is metered under its own name, so a restart resumes both
    correctly and neither can spend the other's allowance."""
    db = str(tmp_path / "credits.db")
    mem = MarketMemory(db)
    try:
        pool = _pool(FREE, PAID, memory=mem)
        pool.record(FREE, 4)
        pool.record(PAID, 25)
    finally:
        mem.close()

    mem2 = MarketMemory(db)
    try:
        revived = {s["meter"]: s for s in _pool(FREE, PAID,
                                                memory=mem2).snapshot()}
        assert revived["the_odds_api_free"]["used"] == 4
        assert revived["the_odds_api"]["used"] == 25
    finally:
        mem2.close()


def test_the_report_names_which_allowance_is_spent():
    """So an exhausted FREE key reads as 'the free tier is done', not 'the
    source is broken'."""
    pool = _pool(FREE, PAID)
    pool.record(FREE, 10)
    text = pool.describe()
    assert "the_odds_api_free 0/10" in text and "the_odds_api 100/100" in text
    assert pool.used() == 10 and pool.remaining() == 100
