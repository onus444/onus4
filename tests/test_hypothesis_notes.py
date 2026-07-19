"""Weekly hypothesis notes: the LLM reads the learning tables and produces an
operator-facing system-channel embed — weekly-deduped, consuming the week only
on a real post, silent without an LLM or a settled sample, never in pricing."""

from types import SimpleNamespace

from engine.hypothesis_notes import due_hypothesis_notes
from store.market_memory import MarketMemory


class _LLM:
    def __init__(self, text="Hypothesis: venue splits overclaim — test X."):
        self.text = text
        self.calls = []

    def create(self, role, *, messages, max_tokens, system=None, cache=True,
               **kw):
        self.calls.append({"role": role, "messages": messages})
        return SimpleNamespace(
            content=[SimpleNamespace(text=self.text)]), "model-x"


def _seed_tables(mem):
    mem.system.set_system_state("wnba_attribution", {
        "settled": 230,
        "factors": [{"key": "venue_factor", "label": "Home/away split",
                     "n": 122, "predicted": 0.73, "realized": 0.60,
                     "gap": -0.13, "verdict": "unreliable"}],
        "misses": {"n": 80, "projection_misses": 78, "line_misses": 2,
                   "near_misses": 26, "blowout_misses": 24},
        "dampeners": {"venue_factor": 0.667}})
    mem.system.set_system_state("wnba_data_audit", {
        "settled": 230, "layers": [
            {"layer": "consensus_line", "present_n": 150, "absent_n": 80,
             "delta": 0.11, "miss_missing_rate": 0.45,
             "hit_missing_rate": 0.18, "verdict": "load_bearing"}]})


def test_notes_post_weekly_and_feed_the_llm_the_real_tables():
    mem = MarketMemory(":memory:")
    try:
        _seed_tables(mem)
        llm = _LLM()
        embed = due_hypothesis_notes(mem, SimpleNamespace(), llm)
        assert embed and "hypothesis notes" in embed["title"]
        assert "venue splits overclaim" in embed["description"]
        # The LLM saw the actual numbers, both tables.
        sent = llm.calls[0]["messages"][0]["content"]
        assert '"gap": -0.13' in sent and '"miss_missing_rate": 0.45' in sent
        assert llm.calls[0]["role"] == "hypothesis"

        # Same week → deduped, no second call.
        assert due_hypothesis_notes(mem, SimpleNamespace(), llm) is None
        assert len(llm.calls) == 1
    finally:
        mem.close()


def test_silent_and_week_unconsumed_without_llm_or_sample():
    mem = MarketMemory(":memory:")
    try:
        _seed_tables(mem)
        # No LLM → silent, week NOT consumed…
        assert due_hypothesis_notes(mem, SimpleNamespace(), None) is None
        # …so the next scan WITH an LLM still posts.
        assert due_hypothesis_notes(mem, SimpleNamespace(), _LLM()) is not None
    finally:
        mem.close()
    # No settled sample anywhere → silent.
    mem = MarketMemory(":memory:")
    try:
        assert due_hypothesis_notes(mem, SimpleNamespace(), _LLM()) is None
    finally:
        mem.close()


def test_flag_off_and_failed_call_are_silent():
    class _Boom:
        def create(self, *a, **k):
            raise RuntimeError("api down")
    mem = MarketMemory(":memory:")
    try:
        _seed_tables(mem)
        off = SimpleNamespace(hypothesis_notes_enabled=False)
        assert due_hypothesis_notes(mem, off, _LLM()) is None
        # A failed call: no post, week unconsumed (retries next scan).
        assert due_hypothesis_notes(mem, SimpleNamespace(), _Boom()) is None
        assert due_hypothesis_notes(mem, SimpleNamespace(), _LLM()) is not None
    finally:
        mem.close()
