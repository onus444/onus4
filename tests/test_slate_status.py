"""One sport-agnostic rule decides whether a slate was actually READ.

An empty game list means two opposite things — a real off-day, or a feed that
refused us — and publishing the second as the first is what let an ESPN 403 read
as "no games today" for a full slate. These tests pin the distinction, and pin
that an older document without the stamp still reads as a genuine read.
"""

from core.slate_status import OK, SOURCE_ERROR, failed, stamp, status_of


def test_no_error_stamps_ok():
    """A successful fetch marks the board readable, so an empty list on it is a
    trustworthy off-day."""
    assert stamp(None) == {"slate_status": OK, "slate_error": None}
    assert failed(stamp(None)) is False


def test_error_stamps_source_error_and_keeps_the_reason():
    """A refused fetch marks the board untrustworthy AND carries why — the site
    needs the distinction, an operator needs the cause."""
    s = stamp("HTTPError: 403 Client Error: Forbidden")
    assert s["slate_status"] == SOURCE_ERROR
    assert "403" in s["slate_error"]
    assert failed(s) is True


def test_absent_stamp_reads_as_a_real_read():
    """The fields are additive: a document written before they existed described
    a genuine read, so it must never be shown as a source failure."""
    assert status_of({}) == OK
    assert status_of(None) == OK
    assert status_of({"games": []}) == OK
    assert failed({"games": []}) is False


def test_unrecognized_status_never_masquerades_as_failure():
    """Only the exact failure marker means failure — garbage degrades to OK
    rather than crying wolf on every board."""
    assert status_of({"slate_status": "weird"}) == OK
    assert status_of({"slate_status": SOURCE_ERROR}) == SOURCE_ERROR


def test_empty_error_string_is_not_a_failure():
    """A blank message is not a failure — only a real reason counts, so an empty
    string can't flip a healthy board into an error state."""
    assert stamp("")["slate_status"] == OK
