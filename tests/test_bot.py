"""End-to-end: a real headless Chromium against the mock portal."""

from collections import Counter

from bench.data import generate
from bench.naive import run_naive
from bench.server import PASSWORD, USERNAME
from portal_rpa.records import load_records
from portal_rpa.runner import run_batch


def copies(portal) -> Counter:
    return Counter(s["invoice_number"] for s in portal.submissions())


def test_happy_path(fresh, settings, batch):
    path, items = batch
    report = run_batch(items, settings, path.parent)
    assert report["counts"] == {"submitted": 3}
    subs = fresh.submissions()
    assert len(subs) == 3
    first = items[0].record
    saved = next(s for s in subs if s["invoice_number"] == first.invoice_number)
    assert saved["po_number"] == first.po_number and saved["invoice_date"] == first.portal_date
    assert len(saved["lines"]) == len(first.line_items) and saved["pdf_name"].endswith(".pdf")
    assert (settings.out_dir / "report.md").read_text().count("| submitted | LF-") == 3


def test_rerun_skips_finished_records(fresh, settings, batch):
    path, items = batch
    run_batch(items, settings, path.parent)
    report = run_batch(items, settings, path.parent)  # same ledger
    assert all("earlier run" in o["detail"] for o in report["outcomes"])
    assert len(fresh.submissions()) == 3


def test_finds_submissions_it_did_not_make(fresh, settings, batch, tmp_path):
    path, items = batch
    run_batch(items, settings, path.parent)
    settings.out_dir = tmp_path / "other-run"  # new ledger: only the portal knows
    report = run_batch(items, settings, path.parent)
    assert report["counts"] == {"already_submitted": 3}
    assert max(copies(fresh).values()) == 1


def test_error_after_save_does_not_duplicate(fresh, settings, batch):
    """The case that breaks naive retries: the portal saves, then returns a 500."""
    path, items = batch
    fresh.reset(p_500_after=1.0)
    report = run_batch(items, settings, path.parent)
    assert report["counts"] == {"submitted": 3}
    assert all(o["attempts"] == 2 for o in report["outcomes"])  # found on the retry
    assert set(copies(fresh).values()) == {1}


def test_naive_retries_create_duplicates(fresh, batch):
    path, items = batch
    fresh.reset(p_500_after=1.0)
    run_naive(items, fresh.url, USERNAME, PASSWORD, path.parent)
    assert set(copies(fresh).values()) == {3}  # every retry filed the invoice again


def test_persistent_errors_fail_with_evidence(fresh, settings, batch):
    path, items = batch
    fresh.reset(p_500_before=1.0)
    settings.max_attempts = 2
    report = run_batch(items[:1], settings, path.parent)
    (o,) = report["outcomes"]
    assert o["status"] == "failed" and o["attempts"] == 2
    assert fresh.submissions() == []
    names = {a.rsplit("/", 1)[-1] for a in o["artifacts"]}
    assert names == {"page.png", "page.html", "trace.zip"}
    assert "Needs attention" in (settings.out_dir / "report.md").read_text()


def test_maintenance_modal_is_dismissed(fresh, settings, batch):
    path, items = batch
    fresh.reset(p_modal=1.0)
    report = run_batch(items, settings, path.parent)
    assert report["counts"] == {"submitted": 3}
    assert fresh.stats()["modals"] > 5


def test_session_expiry_relogin(fresh, settings, batch):
    path, items = batch
    fresh.reset(session_max_requests=12)  # a full submission takes ~10 requests
    report = run_batch(items, settings, path.parent)
    assert report["counts"] == {"submitted": 3}
    assert report["logins"] >= 2 and fresh.stats()["expired_sessions"] >= 1
    assert set(copies(fresh).values()) == {1}


def test_unknown_po_rejected_without_retry(fresh, settings, tmp_path):
    path = generate(tmp_path / "d", valid=0, bad_total=0, unknown_po=1)
    report = run_batch(load_records(path), settings, path.parent)
    (o,) = report["outcomes"]
    assert o["status"] == "rejected" and o["attempts"] == 1
    assert "PO-9999" in o["detail"] and fresh.submissions() == []


def test_invalid_records_never_reach_the_portal(fresh, settings, tmp_path):
    path = generate(tmp_path / "d", valid=0, bad_total=2, unknown_po=0)
    report = run_batch(load_records(path), settings, path.parent)
    assert report["counts"] == {"rejected": 2}
    assert fresh.stats()["requests"] == 0
