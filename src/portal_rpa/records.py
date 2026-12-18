"""Input records, and the checks that run before the browser opens.

Field names follow DocExtract's invoice schema (github.com/Muhammad-Ilyas146/docextract), plus
the two things a portal needs that an invoice extractor doesn't produce: the purchase order and
the PDF to attach. Anything that would certainly be rejected is caught here, without spending a
portal session on it.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError, field_validator

CURRENCIES = {"USD", "EUR", "GBP", "PKR"}


class LineItem(BaseModel):
    description: str = Field(min_length=1)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)


class InvoiceRecord(BaseModel):
    invoice_number: str = Field(min_length=1)
    po_number: str
    invoice_date: date
    currency: str = "USD"
    vendor_name: str | None = None
    tax: Decimal = Decimal("0")
    total: Decimal
    line_items: list[LineItem] = Field(min_length=1)
    pdf_path: Path

    @field_validator("invoice_number", "po_number")
    @classmethod
    def strip(cls, v: str) -> str:
        return v.strip()

    @property
    def portal_date(self) -> str:
        return self.invoice_date.strftime("%d/%m/%Y")  # the portal wants DD/MM/YYYY

    def problems(self, base_dir: Path | None = None) -> list[str]:
        """Reasons this record would be rejected, found without opening the portal."""
        out = []
        computed = sum(x.quantity * x.unit_price for x in self.line_items) + self.tax
        if abs(computed - self.total) > Decimal("0.01"):
            out.append(f"total {self.total} does not equal line items plus tax ({computed})")
        if self.currency not in CURRENCIES:
            out.append(f"currency {self.currency} is not accepted by the portal")
        pdf = self.resolve_pdf(base_dir)
        if not pdf.exists():
            out.append(f"PDF not found: {self.pdf_path}")
        elif pdf.read_bytes()[:4] != b"%PDF":
            out.append(f"{self.pdf_path} is not a PDF")
        elif pdf.stat().st_size > 2_000_000:
            out.append(f"{self.pdf_path} is larger than the portal's 2 MB limit")
        return out

    def resolve_pdf(self, base_dir: Path | None = None) -> Path:
        return (
            self.pdf_path
            if self.pdf_path.is_absolute() or base_dir is None
            else base_dir / self.pdf_path
        )


class LoadedRecord(BaseModel):
    key: str
    record: InvoiceRecord | None = None
    errors: list[str] = Field(default_factory=list)


def load_records(path: str | Path) -> list[LoadedRecord]:
    """Read a JSON array or JSON Lines file. Each item is either a flat record or a DocExtract
    document ({"data": {...invoice fields...}}) with po_number and pdf_path next to it."""
    path = Path(path)
    text = path.read_text()
    items = (
        json.loads(text)
        if text.lstrip().startswith("[")
        else [json.loads(line) for line in text.splitlines() if line.strip()]
    )
    out = []
    for i, item in enumerate(items, 1):
        if isinstance(item.get("data"), dict):
            item = {**item["data"], **{k: v for k, v in item.items() if k != "data"}}
        key = str(item.get("invoice_number") or f"row-{i}")
        try:
            rec = InvoiceRecord.model_validate(item)
        except ValidationError as e:
            msgs = [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()]
            out.append(LoadedRecord(key=key, errors=msgs))
            continue
        out.append(LoadedRecord(key=key, record=rec, errors=rec.problems(path.parent)))
    return out
