"""Read leads out of an Excel or CSV export and clean them."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from openpyxl import load_workbook

# Header names seen in ad-platform exports and hand-made sheets.
COLUMNS = {
    "name": {"name", "full name", "candidate name", "lead name", "candidate"},
    "phone": {"phone", "phone number", "mobile", "mobile number", "contact", "contact number", "whatsapp number"},
    "language": {"language", "preferred language"},
    "area": {"area", "city", "location", "locality"},
    "source": {"source", "platform", "ad name", "campaign", "campaign name", "ad source"},
    "sim_persona": {"simulated behaviour", "simulated behavior"},
}
LANGUAGES = {"hindi": "HINDI", "english": "ENGLISH", "marathi": "MARATHI"}
MAX_ROWS = 10_000


@dataclass
class ParsedSheet:
    leads: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)


class SheetError(ValueError):
    """The file cannot be used at all."""


def normalise_phone(value) -> str | None:
    """Return +91XXXXXXXXXX, or None if it is not an Indian mobile number."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    digits = re.sub(r"\D", "", re.sub(r"\.0$", "", str(value).strip()))
    if len(digits) == 14 and digits.startswith("0091"):
        digits = digits[4:]
    elif len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return "+91" + digits if re.fullmatch(r"[6-9]\d{9}", digits) else None


def _header(value) -> str:
    return re.sub(r"[\s_\-]+", " ", str(value or "")).strip().lower()


def _rows(filename: str, data: bytes) -> list[list]:
    if filename.lower().endswith(".csv"):
        return [list(r) for r in csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace")))]
    if not filename.lower().endswith((".xlsx", ".xlsm")):
        raise SheetError("Upload an .xlsx or .csv file. Older .xls files need to be saved as .xlsx first.")
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise SheetError("This file could not be opened as an Excel workbook.") from exc
    return [list(r) for r in book.worksheets[0].iter_rows(values_only=True)]


def parse(filename: str, data: bytes, default_language: str = "HINDI",
          known_phones: set[str] = frozenset(), suppressed: set[str] = frozenset()) -> ParsedSheet:
    rows = _rows(filename, data)
    head_index, mapping = None, {}
    for i, row in enumerate(rows[:10]):  # tolerate a title row above the headers
        found = {}
        for col, cell in enumerate(row):
            for key, names in COLUMNS.items():
                if key not in found and _header(cell) in names:
                    found[key] = col
        if "phone" in found and "name" in found:
            head_index, mapping = i, found
            break
    if head_index is None:
        raise SheetError("No name and phone columns found. Add headers such as 'Full name' and 'Phone number'.")
    body = rows[head_index + 1:]
    if len(body) > MAX_ROWS:
        raise SheetError(f"This file has {len(body):,} rows. Upload at most {MAX_ROWS:,} at a time.")

    headers, out, seen = rows[head_index], ParsedSheet(), set()
    for number, row in enumerate(body, start=head_index + 2):
        if not any(str(c).strip() for c in row if c is not None):
            continue

        def cell(key):
            col = mapping.get(key)
            value = row[col] if col is not None and col < len(row) else None
            return str(value).strip() if value is not None else ""

        name = re.sub(r"\s+", " ", cell("name"))
        raw_phone = row[mapping["phone"]] if mapping["phone"] < len(row) else None
        phone = normalise_phone(raw_phone)
        problem = None
        if not name:
            problem = "Name is missing"
        elif not phone:
            problem = "Not a valid Indian mobile number"
        elif phone in suppressed:
            problem = "Asked not to be called"
        elif phone in seen:
            problem = "Same number appears earlier in this file"
        elif phone in known_phones:
            problem = "Already uploaded"
        if problem:
            out.rejected.append({"row": number, "name": name, "phone": str(raw_phone or ""), "problem": problem})
            continue
        seen.add(phone)
        used = set(mapping.values())
        out.leads.append({
            "name": name, "phone": phone,
            "language": LANGUAGES.get(cell("language").lower(), default_language),
            "area": cell("area"), "source": cell("source"),
            "sim_persona": cell("sim_persona").lower().replace(" ", "_") or None,
            "extra": {str(h): str(v) for c, (h, v) in enumerate(zip(headers, row))
                      if c not in used and h is not None and v is not None},
        })
    return out
