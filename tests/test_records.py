import json

from bench.data import generate
from portal_rpa.records import load_records


def test_generated_batch_is_flagged_correctly(tmp_path):
    path = generate(tmp_path, valid=6, bad_total=2, unknown_po=2)
    kinds = {r["invoice_number"]: r["_kind"] for r in json.loads(path.read_text())}
    items = load_records(path)
    flagged = {i.key for i in items if i.errors}
    assert flagged == {k for k, v in kinds.items() if v == "bad_total"}
    # Unknown POs can only be detected on the portal, so they pass pre-validation.
    assert all("does not equal" in i.errors[0] for i in items if i.errors)


def test_portal_date_format(tmp_path):
    rec = load_records(generate(tmp_path, valid=1, bad_total=0, unknown_po=0))[0].record
    d = rec.invoice_date
    assert rec.portal_date == f"{d.day:02d}/{d.month:02d}/{d.year}"


def _write(tmp_path, items, jsonl=False):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 test")
    (tmp_path / "b.txt").write_text("not a pdf")
    path = tmp_path / ("r.jsonl" if jsonl else "r.json")
    path.write_text("\n".join(json.dumps(i) for i in items) if jsonl else json.dumps(items))
    return load_records(path)


BASE = {
    "invoice_number": "INV-1",
    "po_number": "PO-4500",
    "invoice_date": "2026-03-05",
    "total": "25.00",
    "line_items": [{"description": "x", "quantity": 1, "unit_price": "25"}],
    "pdf_path": "a.pdf",
}


def test_valid_record_and_jsonl(tmp_path):
    (item,) = _write(tmp_path, [BASE], jsonl=True)
    assert item.errors == [] and item.record.total == 25


def test_problems_found_before_the_portal(tmp_path):
    items = _write(
        tmp_path,
        [
            {**BASE, "invoice_number": "A", "pdf_path": "missing.pdf"},
            {**BASE, "invoice_number": "B", "pdf_path": "b.txt"},
            {**BASE, "invoice_number": "C", "currency": "JPY"},
            {**BASE, "invoice_number": "D", "invoice_date": "05/03/2026"},
            {**BASE, "invoice_number": "E", "line_items": []},
        ],
    )
    errors = {i.key: " ".join(i.errors) for i in items}
    assert "not found" in errors["A"]
    assert "not a PDF" in errors["B"]
    assert "JPY" in errors["C"]
    assert "invoice_date" in errors["D"]
    assert "line_items" in errors["E"]


def test_docextract_document_shape(tmp_path):
    doc = {
        "id": "abc",
        "status": "done",
        "po_number": "PO-4500",
        "pdf_path": "a.pdf",
        "data": {k: v for k, v in BASE.items() if k not in ("po_number", "pdf_path")},
    }
    (item,) = _write(tmp_path, [doc])
    assert item.errors == [] and item.record.po_number == "PO-4500"
