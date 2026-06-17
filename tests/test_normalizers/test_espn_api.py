"""ESPN normalizer: injuries → InjuryReport; empty list is source_returned_empty;
unknown id is entity_not_found."""

from data_normalization.normalizers.espn_api import ESPNAPINormalizer


class _FakeESPN:
    def __init__(self, injuries):
        self._inj = injuries

    def get_team_injuries(self, espn_id):
        return self._inj


def test_disabled_when_source_missing():
    rep = ESPNAPINormalizer(None).get_injuries(10)
    assert rep.meta.is_empty and rep.meta.empty_reason == "disabled"


def test_entity_not_found_without_id():
    rep = ESPNAPINormalizer(_FakeESPN([])).get_injuries(None)
    assert rep.meta.is_empty and rep.meta.empty_reason == "entity_not_found"


def test_empty_list_is_source_returned_empty():
    rep = ESPNAPINormalizer(_FakeESPN([])).get_injuries(10)
    assert rep.meta.is_empty and rep.meta.empty_reason == "source_returned_empty"


def test_populated():
    rep = ESPNAPINormalizer(_FakeESPN([
        {"player": "Aaron Judge", "status": "Day-To-Day"},
        {"player": "Gerrit Cole", "status": "IL-60"}])).get_injuries(10)
    assert not rep.meta.is_empty
    assert rep.team_id == "10"
    assert len(rep.injuries) == 2
