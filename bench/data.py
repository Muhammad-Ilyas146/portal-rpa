"""Generate a batch of invoice records (and their PDFs) like an accounts team would have."""

import json
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ITEMS = [
    "Hex bolts M8",
    "Steel brackets",
    "Safety gloves",
    "Hydraulic hose 2m",
    "Bearings 6204",
    "Cable ties (100)",
    "Welding rods",
    "Pallet wrap",
    "Filter cartridges",
    "Gasket set",
]
OPEN_POS = [f"PO-{n}" for n in range(4500, 4530)]


def tiny_pdf(text: str) -> bytes:
    return (f"%PDF-1.4\n1 0 obj<<>>endobj\n% {text}\ntrailer<<>>\n%%EOF\n").encode()


def generate(
    folder: Path, valid: int = 50, bad_total: int = 5, unknown_po: int = 5, seed: int = 7
) -> Path:
    """Writes records.json and pdfs/ into folder. Bad records are mixed in at random."""
    rng = random.Random(seed)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pdfs").mkdir(exist_ok=True)
    kinds = ["valid"] * valid + ["bad_total"] * bad_total + ["unknown_po"] * unknown_po
    rng.shuffle(kinds)
    records = []
    for i, kind in enumerate(kinds, 1):
        number = f"ACME-{2026_0000 + i}"
        lines = [
            {
                "description": rng.choice(ITEMS),
                "quantity": rng.randint(1, 40),
                "unit_price": str(Decimal(rng.randint(50, 9000)) / 100),
            }
            for _ in range(rng.randint(1, 4))
        ]
        tax = Decimal(rng.randint(0, 2000)) / 100
        total = sum(Decimal(x["quantity"]) * Decimal(x["unit_price"]) for x in lines) + tax
        if kind == "bad_total":
            total += Decimal("10.00")  # the kind of typo pre-validation should catch
        pdf = folder / "pdfs" / f"{number}.pdf"
        pdf.write_bytes(tiny_pdf(number))
        records.append(
            {
                "invoice_number": number,
                "po_number": "PO-9999" if kind == "unknown_po" else rng.choice(OPEN_POS),
                "invoice_date": (date(2026, 3, 1) + timedelta(days=rng.randint(0, 20))).isoformat(),
                "currency": "USD",
                "vendor_name": "Acme Industrial Supplies",
                "line_items": lines,
                "tax": str(tax),
                "total": str(total),
                "pdf_path": f"pdfs/{number}.pdf",
                "_kind": kind,
            }
        )
    out = folder / "records.json"
    out.write_text(json.dumps(records, indent=2))
    return out
