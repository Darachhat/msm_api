"""Migrate opening and added stock from JSON seed data or a TSV report into MSM.

Default JSON data:
    scripts/data/stock_14_2012_26.json (matches migrations/023_migrate_stock_14_2012_26.sql)

Usage (dry-run):
    python scripts/migrate_stock_from_report.py

Usage (apply to live DB):
    python scripts/migrate_stock_from_report.py --apply
"""

import argparse
from dataclasses import dataclass
from datetime    import date, datetime, time
from decimal     import Decimal
import json
from pathlib     import Path
import sys
from typing      import Dict, List, Optional, Tuple
import unicodedata

# Allow running directly as `python scripts/migrate_stock_from_report.py`
_API_ROOT     = Path(__file__).resolve().parents[1]
_DEFAULT_FILE = _API_ROOT / "scripts" / "data" / "stock_14_2012_26.json"
if str(_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_API_ROOT))

from app.core.constants         import PHNOM_PENH_TZ, UTC_TZ, to_naive_utc, utc_now_naive
from app.core.db                import Session
from app.models.base_data_model import MEDICINE_MODEL
from app.models.data_model      import (
    STOCK_BATCH_MODEL
    , STOCK_LEDGER_MODEL
    , STOCK_MOVEMENT_MODEL
)

# Generic / alternate names in TSV spreadsheets -> canonical base_data.medicine.code
NAME_ALIASES: Dict[Tuple[str, str], str] = {
    ("etamsylate", "250mg")              : "INJ_DICYNONE_250MG"
    , ("l-ornithine l-aspartate", "10ml"): "INJ_HEPAGART_10ML"
    , ("methylprednisolone", "125mg")    : "INJ_SOLUMEDROL_125MG"
    , ("piperacillin/tazobactam", "4,5g"): "INJ_TAZINE_4_5G"
    , ("piperacillin/tazobactam", "4.5g"): "INJ_TAZINE_4_5G"
    , ("vecuronium", "10mg")             : "INJ_NORCURON_10MG"
}

FORM_MAP: Dict[str, str] = {
    "amp"      : "AMP"
    , "fl"     : "FL"
    , "gel"    : "GEL"
    , "solution": "SOLUTION"
    , "aerosol": "AEROSOL"
    , "tablet" : "TABLET"
}


@dataclass
class StockSeedItem:
    medicine_code : str
    batch_no      : str
    source        : str
    qty           : Decimal
    input_date    : date
    movement_date : datetime
    note          : str


@dataclass
class ParsedStockRow:
    row_no      : int
    name        : str
    form        : str
    dosage      : str
    opening_qty : Decimal
    added_qty   : Decimal
    used_qty    : Decimal
    remaining   : Decimal


def _norm(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", (text or "").strip().lower())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _parse_qty(raw: str) -> Decimal:
    cleaned = (raw or "").strip()
    if not cleaned:
        return Decimal("0")
    return Decimal(cleaned)


def parse_report_tsv(file_path: Path) -> List[ParsedStockRow]:
    lines = file_path.read_text(encoding="utf-8").splitlines()
    rows: List[ParsedStockRow] = []

    for line in lines:
        cols = line.split("\t")
        if not cols or not cols[0].strip().isdigit():
            continue

        row_no      = int(cols[0].strip())
        name        = cols[1].strip() if len(cols) > 1 else ""
        form        = cols[2].strip() if len(cols) > 2 else ""
        dosage      = cols[3].strip() if len(cols) > 3 else ""
        opening_qty = _parse_qty(cols[4] if len(cols) > 4 else "")
        added_qty   = _parse_qty(cols[5] if len(cols) > 5 else "")
        used_qty    = _parse_qty(cols[13] if len(cols) > 13 else "")
        remaining   = _parse_qty(cols[14] if len(cols) > 14 else "")

        if opening_qty + added_qty - used_qty != remaining:
            raise ValueError(
                f"Row {row_no} ({name}) math mismatch: "
                f"opening({opening_qty}) + added({added_qty}) - used({used_qty}) != remaining({remaining})"
            )

        rows.append(
            ParsedStockRow(
                row_no        = row_no
                , name        = name
                , form        = form
                , dosage      = dosage
                , opening_qty = opening_qty
                , added_qty   = added_qty
                , used_qty    = used_qty
                , remaining   = remaining
            )
        )
    return rows


def resolve_medicine(row: ParsedStockRow, meds: List[MEDICINE_MODEL]) -> MEDICINE_MODEL:
    by_code = {m.code: m for m in meds}

    alias_key = (_norm(row.name), _norm(row.dosage))
    if alias_key in NAME_ALIASES:
        code = NAME_ALIASES[alias_key]
        if code in by_code:
            return by_code[code]

    cands = [m for m in meds if _norm(m.name) == _norm(row.name)]
    if len(cands) > 1 and row.dosage:
        dosage_cands = [m for m in cands if _norm(m.dosage or "") == _norm(row.dosage)]
        if dosage_cands:
            cands = dosage_cands

    if len(cands) > 1 and row.form:
        target_form = FORM_MAP.get(_norm(row.form), row.form.upper())
        form_cands = [m for m in cands if (m.form_code or "").upper() == target_form]
        if form_cands:
            cands = form_cands

    if len(cands) == 1:
        return cands[0]

    if not cands:
        raise LookupError(f"Row {row.row_no}: medicine not found in DB ({row.name!r}, {row.form!r}, {row.dosage!r})")
    raise LookupError(
        f"Row {row.row_no}: ambiguous medicine ({row.name!r}, {row.form!r}, {row.dosage!r}) -> "
        f"{[m.code for m in cands]}"
    )


def load_seed_items(
    file_path      : Path
    , meds         : List[MEDICINE_MODEL]
    , opening_date : date
    , added_date   : date
) -> Tuple[Optional[str], List[StockSeedItem]]:
    raw_text = file_path.read_text(encoding="utf-8")
    stripped = raw_text.lstrip()

    if stripped.startswith("{") or stripped.startswith("["):
        payload = json.loads(raw_text)
        dept    = payload.get("department_code") if isinstance(payload, dict) else None
        raw_items = payload["items"] if isinstance(payload, dict) else payload
        items = [
            StockSeedItem(
                medicine_code   = it["medicine_code"]
                , batch_no      = it["batch_no"]
                , source        = it["source"]
                , qty           = Decimal(str(it["qty"]))
                , input_date    = date.fromisoformat(it["input_date"])
                , movement_date = datetime.fromisoformat(it["movement_date"])
                , note          = it["note"]
            )
            for it in raw_items
        ]
        return dept, items

    # TSV report fallback
    parsed_rows    = parse_report_tsv(file_path)
    open_batch_tag = f"MIG-OPEN-{added_date.strftime('%Y%m%d')}"
    add_batch_tag  = f"MIG-ADD-{added_date.strftime('%Y%m%d')}"
    opening_mv_utc = to_naive_utc(opening_date)
    added_mv_utc   = (
        datetime.combine(added_date, time(8, 0), tzinfo=PHNOM_PENH_TZ)
        .astimezone(UTC_TZ)
        .replace(tzinfo=None)
    )

    items = []
    for r in parsed_rows:
        med   = resolve_medicine(r, meds)
        label = f"{r.name} {r.dosage}".strip()
        if r.opening_qty > 0:
            items.append(
                StockSeedItem(
                    medicine_code   = med.code
                    , batch_no      = open_batch_tag
                    , source        = "Migration Opening Stock"
                    , qty           = r.opening_qty
                    , input_date    = opening_date
                    , movement_date = opening_mv_utc
                    , note          = f"Migrated opening stock (row {r.row_no}: {label})"
                )
            )
        if r.added_qty > 0:
            items.append(
                StockSeedItem(
                    medicine_code   = med.code
                    , batch_no      = add_batch_tag
                    , source        = "Migration Added Stock"
                    , qty           = r.added_qty
                    , input_date    = added_date
                    , movement_date = added_mv_utc
                    , note          = f"Migrated added stock (row {r.row_no}: {label})"
                )
            )
    return None, items


def _upsert_ledger_added(
    session           : Session
    , stock_date      : date
    , department_code : str
    , medicine_id     : object
    , qty             : Decimal
    , username        : str
) -> None:
    ledger = (
        session.query(STOCK_LEDGER_MODEL)
        .filter(
            STOCK_LEDGER_MODEL.stock_date == stock_date
            , STOCK_LEDGER_MODEL.department_code == department_code
            , STOCK_LEDGER_MODEL.medicine_id == medicine_id
        )
        .first()
    )
    if not ledger:
        session.add(
            STOCK_LEDGER_MODEL(
                stock_date        = stock_date
                , department_code = department_code
                , medicine_id     = medicine_id
                , opening_qty     = Decimal("0")
                , added_qty       = qty
                , used_qty        = Decimal("0")
                , remaining_qty   = qty
                , created_by      = username
            )
        )
    else:
        ledger.added_qty        = (ledger.added_qty or Decimal("0")) + qty
        ledger.remaining_qty    = (ledger.opening_qty or Decimal("0")) + ledger.added_qty - (ledger.used_qty or Decimal("0"))
        ledger.updated_by       = username
        ledger.updated_datetime = utc_now_naive()


def _insert_batch_and_movement(
    session           : Session
    , department_code : str
    , med             : MEDICINE_MODEL
    , item            : StockSeedItem
    , username        : str
) -> None:
    batch = STOCK_BATCH_MODEL(
        department_code = department_code
        , medicine_id   = med.id
        , batch_no      = item.batch_no
        , source        = item.source
        , total_qty     = item.qty
        , remaining_qty = item.qty
        , input_date    = item.input_date
        , expire_date   = None
        , note          = item.note
        , created_by    = username
    )
    session.add(batch)
    session.flush()

    session.add(
        STOCK_MOVEMENT_MODEL(
            department_code = department_code
            , medicine_id   = med.id
            , batch_id      = batch.id
            , movement_type = "IN"
            , movement_date = item.movement_date
            , quantity      = item.qty
            , note          = item.note
            , created_by    = username
        )
    )
    _upsert_ledger_added(session, item.input_date, department_code, med.id, item.qty, username)


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate stock quantities from JSON seed or TSV report into MSM DB.")
    parser.add_argument("--file", default=str(_DEFAULT_FILE), help="Path to JSON seed or TSV report file.")
    parser.add_argument("--department", default=None, help="Department code (default: from JSON or SURGICAL_ICU).")
    parser.add_argument("--opening-date", default="2026-12-13", help="Input date for TSV opening stock (YYYY-MM-DD).")
    parser.add_argument("--added-date", default="2026-12-14", help="Input date for TSV added stock (YYYY-MM-DD).")
    parser.add_argument("--username", default="migration", help="Actor username for audit columns.")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database (default is dry-run).")
    args = parser.parse_args()

    file_path = Path(args.file).resolve()
    if not file_path.exists():
        print(f"ERROR: File not found: {file_path}", file=sys.stderr)
        return 1

    opening_date = date.fromisoformat(args.opening_date)
    added_date   = date.fromisoformat(args.added_date)

    with Session() as session:
        meds = (
            session.query(MEDICINE_MODEL)
            .filter(MEDICINE_MODEL.deleted_datetime.is_(None))
            .all()
        )
        med_by_code = {m.code: m for m in meds}

        json_dept, seed_items = load_seed_items(file_path, meds, opening_date, added_date)
        department_code = args.department or json_dept or "SURGICAL_ICU"

        missing_codes = sorted({it.medicine_code for it in seed_items if it.medicine_code not in med_by_code})
        if missing_codes:
            raise LookupError(f"Medicine code(s) not found in DB: {missing_codes}")

        # Idempotent per (department_code, medicine_id, batch_no) — matches 023_migrate_stock_14_2012_26.sql
        existing_pairs = set(
            session.query(STOCK_BATCH_MODEL.medicine_id, STOCK_BATCH_MODEL.batch_no)
            .filter(
                STOCK_BATCH_MODEL.department_code == department_code
                , STOCK_BATCH_MODEL.batch_no.in_({it.batch_no for it in seed_items})
                , STOCK_BATCH_MODEL.deleted_datetime.is_(None)
            )
            .all()
        )

        to_insert = [
            (it, med_by_code[it.medicine_code])
            for it in seed_items
            if (med_by_code[it.medicine_code].id, it.batch_no) not in existing_pairs
        ]

        print(f"Source file        : {file_path}")
        print(f"Department         : {department_code}")
        print(f"Total seed items   : {len(seed_items)} (total qty: {sum(it.qty for it in seed_items)})")
        print(f"Already in DB      : {len(seed_items) - len(to_insert)}")
        print(f"Pending insert     : {len(to_insert)} (total qty: {sum(it.qty for it, _ in to_insert)})")

        if not args.apply:
            print("\nDry-run complete. Re-run with --apply to write to the database.")
            return 0

        for it, med in to_insert:
            _insert_batch_and_movement(
                session           = session
                , department_code = department_code
                , med             = med
                , item            = it
                , username        = args.username
            )

        session.commit()
        print("\nMigration committed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
