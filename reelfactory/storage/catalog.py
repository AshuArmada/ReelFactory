"""Bulk product catalog import from CSV or TSV.

A shop with forty products should not have to fill in forty forms. This reads
a spreadsheet export -- one row per product, one column per ``Product``
field -- and turns each row into a ``products/<slug>/product.yaml`` plus an
empty ``photos/`` folder for the pictures to go in.

Two steps, always:

- ``parse_catalog`` judges every row and touches nothing on disk. Both the CLI
  (``import`` without ``--write``) and the web page show this preview first.
- ``write_products`` creates the folders, and only for a catalog with no
  problems at all: a half-imported file is harder to fix than a rejected one.

A row is judged by ``Product.check_fields`` -- the same function
``Product.load`` uses -- so a row the preview calls valid cannot fail to load
later for a field reason. (It will not *build* until photos are added: that is
the next step, and the dashboard says so.)
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
import io
from pathlib import Path
import re
import shutil

from ..domain import looks as templates
from ..domain.models import CTA_ACTIONS, INTENTS, Product, read_yaml, write_yaml

MAX_ROWS = 500
MAX_CELL = 2000
MAX_BYTES = 1024 * 1024

TEXT_FIELDS = ("slug", "name_en", "name_hi", "price", "old_price", "intent", "cta_action",
               "offer", "urgency", "material", "sizes", "warranty", "delivery", "template")
LIST_FIELDS = ("usp_en", "usp_hi", "must_say", "avoid")
SPEC_PREFIX = "spec:"
# Friendly spellings a spreadsheet is likely to use for the same column.
ALIASES = {"name": "name_en", "usp": "usp_en", "usps": "usp_en", "mrp": "old_price",
           "cta": "cta_action"}

_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?")
_RESERVED = re.compile(r"con|prn|aux|nul|com[1-9]|lpt[1-9]")
_FIELD_ORDER = [f for f in Product.__dataclass_fields__ if f not in {"slug", "dir", "photos"}]


@dataclass
class CatalogRow:
    line: int                   # spreadsheet row number, header = 1
    slug: str
    data: dict                  # the product.yaml mapping this row would write
    errors: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def name(self) -> str:
        return str(self.data.get("name_en", ""))


def _header(name: str) -> str:
    raw = (name or "").strip().lstrip("﻿").strip()
    if raw.lower().startswith(SPEC_PREFIX):
        return SPEC_PREFIX + raw[len(SPEC_PREFIX):].strip()
    key = re.sub(r"[\s-]+", "_", raw.lower())
    return ALIASES.get(key, key)


def _delimiter(text: str) -> str:
    first = text.lstrip("﻿").split("\n", 1)[0]
    return "\t" if first.count("\t") > first.count(",") else ","


def split_list(cell: str) -> list:
    """A multi-value cell: items separated by ``|`` or by line breaks."""
    return [part.strip() for part in re.split(r"\||\r?\n", cell or "") if part.strip()]


def parse_catalog(text: str, existing_slugs: set | None = None) -> list:
    """Every data row of a CSV/TSV catalog, each with its problems listed.

    Raises ValueError only for a file that cannot be read as a catalog at all
    (no header, an unknown column, too many rows). Row problems -- a bad slug,
    a missing name, a slug already used -- are reported per row instead, so
    the preview can show all of them at once.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("The catalog is empty. Paste CSV text or choose a .csv / .tsv file.")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Catalogs are limited to 1 MB. Split the file and import it in parts.")
    reader = csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=_delimiter(text))
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise ValueError(f"The catalog could not be read as CSV: {exc}.") from None
    # Numbered before blank rows are dropped, so "row 7" is row 7 in the sheet.
    rows = [(i + 1, r) for i, r in enumerate(rows) if any(c.strip() for c in r)]
    if not rows:
        raise ValueError("The catalog is empty. Paste CSV text or choose a .csv / .tsv file.")

    header_cells = rows[0][1]
    headers = [_header(h) for h in header_cells]
    allowed = set(TEXT_FIELDS) | set(LIST_FIELDS)
    unknown = [header_cells[i].strip() for i, h in enumerate(headers)
               if h and h not in allowed and not (h.startswith(SPEC_PREFIX) and h[len(SPEC_PREFIX):])]
    if unknown:
        raise ValueError(
            f"Unknown column(s): {', '.join(unknown)}. Use {', '.join(TEXT_FIELDS + LIST_FIELDS)}, "
            "or spec:<label> for any other fact.")
    named = [h for h in headers if h]
    repeated = sorted({h for h in named if named.count(h) > 1})
    if repeated:
        raise ValueError(f"Column(s) listed more than once: {', '.join(repeated)}.")
    for required in ("slug", "name_en", "name_hi"):
        if required not in headers:
            raise ValueError(f"The catalog needs a '{required}' column.")
    body = rows[1:]
    if len(body) > MAX_ROWS:
        raise ValueError(f"Import up to {MAX_ROWS} products at a time; this file has {len(body)}.")

    existing = set(existing_slugs or ())
    parsed = [_parse_row(headers, cells, number) for number, cells in body]
    counts: dict = {}
    for row in parsed:
        if row.slug:
            counts[row.slug] = counts.get(row.slug, 0) + 1
    for row in parsed:
        if row.slug and counts[row.slug] > 1:
            row.errors.append(f"slug '{row.slug}' appears more than once in this file")
        if row.slug and row.slug in existing:
            row.errors.append(f"a product named '{row.slug}' already exists")
    return parsed


def _parse_row(headers, cells, line: int) -> CatalogRow:
    errors, data, specs = [], {}, {}
    if len(cells) > len(headers) and any(c.strip() for c in cells[len(headers):]):
        errors.append("has more cells than the header has columns")
    for header, cell in zip(headers, cells):
        if not header:
            continue
        value = cell.strip()
        if len(value) > MAX_CELL:
            errors.append(f"'{header}' is longer than {MAX_CELL} characters")
            continue
        if not value:
            continue
        if header.startswith(SPEC_PREFIX):
            specs[header[len(SPEC_PREFIX):]] = value
        elif header in LIST_FIELDS:
            data[header] = split_list(value)
        else:
            data[header] = value

    slug = data.pop("slug", "")
    if not slug:
        errors.append("slug is missing")
    elif not _SLUG.fullmatch(slug) or _RESERVED.fullmatch(slug):
        errors.append(f"slug '{slug}' must be lowercase letters, numbers and dashes "
                      "(not starting or ending with a dash, and not a Windows device name)")
        slug = ""   # never let an unsafe name reach the collision checks or the disk
    if specs:
        data["specs"] = specs
    if data.get("intent") and data["intent"] not in INTENTS:
        errors.append(f"intent '{data['intent']}' is not one of {', '.join(sorted(INTENTS))}")
    if data.get("cta_action") and data["cta_action"] not in CTA_ACTIONS:
        errors.append(f"cta_action '{data['cta_action']}' is not one of {', '.join(sorted(CTA_ACTIONS))}")
    if data.get("template") and data["template"] not in templates.available():
        errors.append(f"template '{data['template']}' is not one of {', '.join(templates.available())}")
    for required in ("name_en", "name_hi"):
        if not data.get(required):
            errors.append(f"{required} is required")
    if not errors:
        # The final word belongs to the same validator product.yaml is loaded
        # with, so the preview cannot promise something Product.load refuses.
        try:
            data = Product.check_fields(data, f"row {line}")
        except ValueError as exc:
            errors.append(str(exc))
    ordered = {key: data[key] for key in _FIELD_ORDER if key in data}
    return CatalogRow(line=line, slug=slug, data=ordered, errors=errors)


def existing_slugs(products_root: Path) -> set:
    root = Path(products_root)
    return {p.name for p in root.iterdir() if p.is_dir()} if root.is_dir() else set()


def _target(products_root: Path, slug: str) -> Path:
    root = Path(products_root).resolve()
    target = (root / slug).resolve()
    if not _SLUG.fullmatch(slug) or _RESERVED.fullmatch(slug) or target.parent != root:
        raise ValueError(f"'{slug}' is not a safe product folder name.")
    return target


def write_products(rows, products_root: Path) -> list:
    """Create ``<slug>/product.yaml`` + an empty ``photos/`` for every row.

    All or nothing: any invalid row, or a folder that has appeared since the
    preview, stops the import before anything is written, and a failure part
    way through removes only the folders this call created.
    """
    rows = list(rows)
    if not rows:
        raise ValueError("There are no products to create.")
    bad = [r for r in rows if not r.ok]
    if bad:
        raise ValueError(f"{len(bad)} row(s) still have problems; fix them before importing.")
    slugs = [r.slug for r in rows]
    if len(set(slugs)) != len(slugs):
        raise ValueError("The same slug appears more than once.")
    root = Path(products_root)
    root.mkdir(parents=True, exist_ok=True)
    targets = [_target(root, r.slug) for r in rows]
    taken = [t.name for t in targets if t.exists()]
    if taken:
        raise ValueError(f"These product folders already exist: {', '.join(taken)}.")

    created = []
    try:
        for row, target in zip(rows, targets):
            target.mkdir()          # exist_ok=False: a racing creation is an error
            created.append(target)
            (target / "photos").mkdir()
            spec = target / "product.yaml"
            write_yaml(spec, row.data)
            # Read back through the loader's own validator.
            Product.check_fields(read_yaml(spec), spec)
    except BaseException:
        for target in created:
            shutil.rmtree(target, ignore_errors=True)
        raise
    return [t / "product.yaml" for t in created]
