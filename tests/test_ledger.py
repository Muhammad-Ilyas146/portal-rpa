from portal_rpa.ledger import Ledger


def test_ledger_upsert_and_final_states(tmp_path):
    ledger = Ledger(tmp_path / "l.sqlite")
    assert ledger.get("A") is None and not ledger.is_final("A")
    ledger.record("A", "failed", None, 4, "timeout")
    assert not ledger.is_final("A")  # failed records are retried next run
    ledger.record("A", "submitted", "LF-1", 1, None)
    assert ledger.is_final("A") and ledger.get("A")["confirmation"] == "LF-1"
    assert Ledger(tmp_path / "l.sqlite").is_final("A")  # survives reopening
