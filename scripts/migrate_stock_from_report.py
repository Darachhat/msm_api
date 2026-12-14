"""Migrate opening and added stock from a weekly/daily TSV medicine report into MSM.

Usage (dry-run against live DB):
    python scripts/migrate_stock_from_report.py --file ../msm_data/របាយការណ៍ប្រើ_ប្រាស់_សេរ៉ូម_14_2012_26.json

Usage (apply to live DB):
    python scripts/migrate_stock_from_report.py --file ../msm_data/របាយការណ៍ប្រើ_ប្រាស់_សេរ៉ូម_14_2012_26.json --apply
"""

import argparse
from dataclasses import dataclass
from datetime    import date, datetime, time
from decimal     import Decimal
from pathlib     import Path
import re
import sys
from typing      import Dict, List, Optional, Tuple
import unicodedata

# Allow running directly as `python scripts/migrate_stock_from_report.py`
_API_ROOT = Path(__file__).resolve().parents[1]
if str(_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_API_ROOT))

from app.core.constants         import PHNOM_PENH_TZ, UTC_TZ, to_naive_utc, utc_now_naive
from app.core.db                import Session
from app.core.enum              import STATUS_CODE_ENUM
from app.models.base_data_model import MEDICINE_MODEL
from app.models.data_model      import (
    STOCK_BATCH_MODEL
    , STOCK_LEDGER_MODEL
    , STOCK_MOVEMENT_MODEL
)

# Generic / alternate names in the spreadsheet -> canonical base_data.medicine.code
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
    , qty             : Decimal
    , input_date      : date
    , movement_dt_utc : datetime
    , batch_no        : str
    , source          : str
    , note            : str
    , username        : str
) -> None:
    batch = STOCK_BATCH_MODEL(
        department_code = department_code
        , medicine_id   = med.id
        , batch_no      = batch_no
        , source        = source
        , total_qty     = qty
        , remaining_qty = qty
        , input_date    = input_date
        , expire_date   = None
        , note          = note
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
            , movement_date = movement_dt_utc
            , quantity      = qty
            , note          = note
            , created_by    = username
        )
    )
    _upsert_ledger_added(session, input_date, department_code, med.id, qty, username)


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def generate_sql(
    parsed_rows     : List[ParsedStockRow]
    , department    : str
    , opening_date  : date
    , added_date    : date
    , opening_mv_utc: datetime
    , added_mv_utc  : datetime
    , open_batch_tag: str
    , add_batch_tag : str
    , source_name   : str
    , username      : str
) -> str:
    lines: List[str] = [
        "-- ============================================================================="
        , f"-- Stock migration from {source_name} ({department})"
        , f"-- Opening date: {opening_date.isoformat()} | Added date: {added_date.isoformat()}"
        , "-- ============================================================================="
        , "BEGIN;"
        , ""
        , "DO $$"
        , "BEGIN"
        , "    IF EXISTS ("
        , "        SELECT 1 FROM data.stock_batch"
        , f"        WHERE department_code = {_sql_str(department)}"
        , f"          AND batch_no IN ({_sql_str(open_batch_tag)}, {_sql_str(add_batch_tag)})"
        , "          AND deleted_datetime IS NULL"
        , "    ) THEN"
        , f"        RAISE EXCEPTION 'Migration batches already exist for {open_batch_tag} / {add_batch_tag}';"
        , "    END IF;"
        , "END $$;"
        , ""
    ]

    def _resolve_code_sql(r: ParsedStockRow) -> str:
        alias_key = (_norm(r.name), _norm(r.dosage))
        if alias_key in NAME_ALIASES:
            return f"code = {_sql_str(NAME_ALIASES[alias_key])}"
        conds = [f"lower(name) = {_sql_str(r.name.lower())}"]
        if r.dosage:
            conds.append(f"lower(COALESCE(dosage, '')) = {_sql_str(r.dosage.lower())}")
        if r.form:
            target_form = FORM_MAP.get(_norm(r.form), r.form.upper())
            conds.append(f"upper(form_code) = {_sql_str(target_form)}")
        return " AND ".join(conds)

    def _emit_row(
        r         : ParsedStockRow
        , qty     : Decimal
        , in_date : date
        , mv_utc  : datetime
        , tag     : str
        , source  : str
        , label   : str
    ) -> None:
        where_med = _resolve_code_sql(r)
        note      = f"Migrated {label} (row {r.row_no}) from {source_name}"
        lines.extend([
            f"-- Row {r.row_no}: {r.name} ({r.form} {r.dosage}) qty={qty}"
            , "WITH med AS ("
            , f"    SELECT id FROM base_data.medicine WHERE deleted_datetime IS NULL AND {where_med} LIMIT 1"
            , "), ins_batch AS ("
            , "    INSERT INTO data.stock_batch"
            , "        (id, department_code, medicine_id, batch_no, source, total_qty, remaining_qty, input_date, expire_date, note, created_by)"
            , "    SELECT"
            , f"        gen_random_uuid(), {_sql_str(department)}, med.id, {_sql_str(tag)}, {_sql_str(source)},"
            , f"        {qty}, {qty}, DATE {_sql_str(in_date.isoformat())}, NULL, {_sql_str(note)}, {_sql_str(username)}"
            , "    FROM med"
            , "    RETURNING id, medicine_id"
            , "), ins_mv AS ("
            , "    INSERT INTO data.stock_movement"
            , "        (id, department_code, medicine_id, batch_id, movement_type, movement_date, quantity, note, created_by)"
            , "    SELECT"
            , f"        gen_random_uuid(), {_sql_str(department)}, ins_batch.medicine_id, ins_batch.id, 'IN',"
            , f"        TIMESTAMP {_sql_str(mv_utc.strftime('%Y-%m-%d %H:%M:%S'))}, {qty}, {_sql_str(note)}, {_sql_str(username)}"
            , "    FROM ins_batch"
            , ")"
            , "INSERT INTO data.stock_ledger"
            , "    (id, stock_date, department_code, medicine_id, opening_qty, added_qty, used_qty, remaining_qty, requested_qty, supplied_qty, created_by)"
            , "SELECT"
            , f"    gen_random_uuid(), DATE {_sql_str(in_date.isoformat())}, {_sql_str(department)}, med.id,"
            , f"    0, {qty}, 0, {qty}, 0, 0, {_sql_str(username)}"
            , "FROM med"
            , "ON CONFLICT (stock_date, department_code, medicine_id) DO UPDATE SET"
            , "    added_qty        = data.stock_ledger.added_qty + EXCLUDED.added_qty,"
            , "    remaining_qty    = data.stock_ledger.opening_qty + data.stock_ledger.added_qty + EXCLUDED.added_qty - data.stock_ledger.used_qty,"
            , f"    updated_by       = {_sql_str(username)},"
            , "    updated_datetime = now();"
            , ""
        ])

    for r in parsed_rows:
        if r.opening_qty > 0:
            _emit_row(r, r.opening_qty, opening_date, opening_mv_utc, open_batch_tag, "Migration Opening Stock", "opening stock")
        if r.added_qty > 0:
            _emit_row(r, r.added_qty, added_date, added_mv_utc, add_batch_tag, "Migration Added Stock", "added stock")

    lines.append("COMMIT;")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate stock quantities from TSV report into MSM DB.")
    parser.add_argument("--file", required=True, help="Path to the TSV/JSON report file.")
    parser.add_argument("--department", default="SURGICAL_ICU", help="Department code (default: SURGICAL_ICU).")
    parser.add_argument("--opening-date", default="2026-12-13", help="Input date for opening stock (YYYY-MM-DD).")
    parser.add_argument("--added-date", default="2026-12-14", help="Input date for added stock (YYYY-MM-DD).")
    parser.add_argument("--username", default="migration", help="Actor username for audit columns.")
    parser.add_argument("--sql-out", help="Write standalone SQL migration file instead of connecting to DB.")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database (default is dry-run).")
    args = parser.parse_args()

    file_path = Path(args.file).resolve()
    if not file_path.exists():
        print(f"ERROR: File not found: {file_path}", file=sys.stderr)
        return 1

    opening_date = date.fromisoformat(args.opening_date)
    added_date   = date.fromisoformat(args.added_date)
    parsed_rows  = parse_report_tsv(file_path)

    open_batch_tag = f"MIG-OPEN-{added_date.strftime('%Y%m%d')}"
    add_batch_tag  = f"MIG-ADD-{added_date.strftime('%Y%m%d')}"

    opening_mv_utc = to_naive_utc(opening_date)
    # 08:00 Phnom Penh time ensures the movement falls inside added_date regardless of day_start_time cutoff
    added_mv_utc = (
        datetime.combine(added_date, time(8, 0), tzinfo=PHNOM_PENH_TZ)
        .astimezone(UTC_TZ)
        .replace(tzinfo=None)
    )

    if args.sql_out:
        sql_text = generate_sql(
            parsed_rows      = parsed_rows
            , department     = args.department
            , opening_date   = opening_date
            , added_date     = added_date
            , opening_mv_utc = opening_mv_utc
            , added_mv_utc   = added_mv_utc
            , open_batch_tag = open_batch_tag
            , add_batch_tag  = add_batch_tag
            , source_name    = file_path.name
            , username       = args.username
        )
        out_path = Path(args.sql_out).resolve()
        out_path.write_text(sql_text, encoding="utf-8")
        print(f"Wrote SQL migration ({len(parsed_rows)} parsed rows) to {out_path}")
        return 0

    with Session() as session:
        existing_mig = (
            session.query(STOCK_BATCH_MODEL)
            .filter(
                STOCK_BATCH_MODEL.department_code == args.department
                , STOCK_BATCH_MODEL.batch_no.in_([open_batch_tag, add_batch_tag])
                , STOCK_BATCH_MODEL.deleted_datetime.is_(None)
            )
            .count()
        )
        if existing_mig > 0:
            print(
                f"ABORT: Found {existing_mig} existing migration batch(es) with tag "
                f"{open_batch_tag} / {add_batch_tag}. Skipping to avoid duplicates."
            )
            return 1

        meds = (
            session.query(MEDICINE_MODEL)
            .filter(MEDICINE_MODEL.deleted_datetime.is_(None))
            .all()
        )

        resolved: List[Tuple[ParsedStockRow, MEDICINE_MODEL]] = [
            (r, resolve_medicine(r, meds)) for r in parsed_rows
        ]

        non_zero_open = [(r, m) for r, m in resolved if r.opening_qty > 0]
        non_zero_add  = [(r, m) for r, m in resolved if r.added_qty > 0]

        print(f"Parsed rows        : {len(parsed_rows)}")
        print(f"Resolved medicines : {len(resolved)}")
        print(f"Opening batches    : {len(non_zero_open)} (total qty: {sum(r.opening_qty for r, _ in non_zero_open)})")
        print(f"Added batches      : {len(non_zero_add)} (total qty: {sum(r.added_qty for r, _ in non_zero_add)})")

        if not args.apply:
            print("\nDry-run complete. Re-run with --apply to write to the database.")
            return 0

        for r, med in non_zero_open:
            _insert_batch_and_movement(
                session           = session
                , department_code = args.department
                , med             = med
                , qty             = r.opening_qty
                , input_date      = opening_date
                , movement_dt_utc = opening_mv_utc
                , batch_no        = open_batch_tag
                , source          = "Migration Opening Stock"
                , note            = f"Migrated opening stock (row {r.row_no}) from {file_path.name}"
                , username        = args.username
            )

        for r, med in non_zero_add:
            _insert_batch_and_movement(
                session           = session
                , department_code = args.department
                , med             = med
                , qty             = r.added_qty
                , input_date      = added_date
                , movement_dt_utc = added_mv_utc
                , batch_no        = add_batch_tag
                , source          = "Migration Added Stock"
                , note            = f"Migrated added stock (row {r.row_no}) from {file_path.name}"
                , username        = args.username
            )

        session.commit()
        print("\nMigration committed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
