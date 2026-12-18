from datetime import date, datetime, timedelta
from decimal  import Decimal
from typing   import Dict, List, Optional, Tuple
from uuid     import UUID, uuid4

from fastapi        import HTTPException, status
from sqlalchemy     import and_, func, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.constants         import (
    phnom_penh_cutoff_utc_bounds
    , to_naive_utc
    , utc_now_naive
    , utc_to_phnom_penh_date
    , utc_to_phnom_penh_report_date
)
from app.core.enum              import STATUS_CODE_ENUM
from app.core.log               import logger
from app.models.base_data_model import APP_SETTING_MODEL, DOCTOR_MODEL, MEDICINE_MODEL, PAYMENT_METHOD_MODEL, REPORT_TYPE_MODEL, SHIFT_MODEL
from app.services.medicine_tab_util import apply_tabs, tab_condition
from app.models.data_model      import (
    PATIENT_ADMISSION_MODEL
    , PATIENT_DISPENSING_ITEM_MODEL
    , PATIENT_DISPENSING_MODEL
    , PATIENT_MODEL
    , STOCK_BATCH_MODEL
    , STOCK_BORROW_MODEL
    , STOCK_LEDGER_MODEL
    , STOCK_MOVEMENT_MODEL
    , USER_MODEL
)
from app.schemas.dispensing_schema import (
    DispensingCreate
    , DispensingItemInput
    , DispensingItemResponse
    , DispensingItemUpdate
    , DispensingLineResponse
    , DispensingResponse
    , DispensingUpdate
    , DispensingVisitCreate
)
from app.services.notification_service import NotificationService


class DispensingService:

    @staticmethod
    def _user_fullname_map(session: Session, usernames: set) -> Dict[str, str]:
        clean_names = {u for u in usernames if u}
        if not clean_names:
            return {}
        rows = (
            session.query(USER_MODEL.username, USER_MODEL.full_name)
            .filter(USER_MODEL.username.in_(clean_names))
            .all()
        )
        return {u: fn for u, fn in rows}


    @staticmethod
    def _resolve_medicine(session: Session, item: DispensingItemInput) -> MEDICINE_MODEL:
        med = None
        if item.medicine_id:
            med = (
                session.query(MEDICINE_MODEL)
                .filter(
                    MEDICINE_MODEL.id == item.medicine_id
                    , MEDICINE_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
        elif item.medicine_code:
            med = (
                session.query(MEDICINE_MODEL)
                .filter(
                    MEDICINE_MODEL.code == item.medicine_code
                    , MEDICINE_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
        if not med:
            logger.warn(
                "DispensingService._resolve_medicine: medicine not found"
                , f"medicine_id: {item.medicine_id}"
                , f"medicine_code: {item.medicine_code}"
            )
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = f"Medicine not found (id={item.medicine_id}, code={item.medicine_code})."
            )
        return med


    @staticmethod
    def _sync_stock_usage(
        session           : Session
        , stock_date      : date | datetime
        , department_code : str
        , medicine_id     : UUID
        , delta_qty       : Decimal
        , username        : str
    ) -> None:
        stock_date = utc_to_phnom_penh_date(stock_date)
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
            ledger = STOCK_LEDGER_MODEL(
                stock_date        = stock_date
                , department_code = department_code
                , medicine_id     = medicine_id
                , opening_qty     = Decimal("0")
                , added_qty       = Decimal("0")
                , used_qty        = max(Decimal("0"), delta_qty)
                , remaining_qty   = Decimal("0") - max(Decimal("0"), delta_qty)
                , created_by      = username
            )
            session.add(ledger)
        else:
            ledger.used_qty = max(Decimal("0"), (ledger.used_qty or Decimal("0")) + delta_qty)
            ledger.remaining_qty = (
                (ledger.opening_qty or Decimal("0"))
                + (ledger.added_qty or Decimal("0"))
                - ledger.used_qty
            )
            ledger.updated_by       = username
            ledger.updated_datetime = utc_now_naive()


    @staticmethod
    def _deduct_fefo_scope(
        session              : Session
        , department_code    : str
        , med                : MEDICINE_MODEL
        , quantity           : Decimal
        , dispense_date      : datetime
        , dispensing_item_id : UUID
        , note               : Optional[str]
        , username           : str
        , stock_scope        : str
        , record_borrow      : bool
    ) -> Decimal:
        """Deduct quantity from usable batches in one stock pool (DAILY or WEEKLY) using FEFO."""
        today   = date.today()
        batches = (
            session.query(STOCK_BATCH_MODEL)
            .filter(
                STOCK_BATCH_MODEL.medicine_id == med.id
                , STOCK_BATCH_MODEL.department_code == department_code
                , STOCK_BATCH_MODEL.stock_scope == stock_scope
                , STOCK_BATCH_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , STOCK_BATCH_MODEL.deleted_datetime.is_(None)
                , STOCK_BATCH_MODEL.remaining_qty > 0
                , or_(
                    STOCK_BATCH_MODEL.expire_date.is_(None)
                    , STOCK_BATCH_MODEL.expire_date >= today
                )
            )
            .order_by(
                STOCK_BATCH_MODEL.expire_date.asc().nullslast()
                , STOCK_BATCH_MODEL.input_date.asc()
                , STOCK_BATCH_MODEL.created_datetime.asc()
            )
            .with_for_update()
            .all()
        )

        remaining_to_deduct = quantity
        now_utc             = utc_now_naive()
        for b in batches:
            if remaining_to_deduct <= 0:
                break
            take = min(b.remaining_qty or Decimal("0"), remaining_to_deduct)
            if take <= 0:
                continue
            b.remaining_qty    = (b.remaining_qty or Decimal("0")) - take
            b.updated_by       = username
            b.updated_datetime = now_utc
            session.add(
                STOCK_MOVEMENT_MODEL(
                    department_code      = department_code
                    , medicine_id        = med.id
                    , batch_id           = b.id
                    , dispensing_item_id = dispensing_item_id
                    , stock_scope        = stock_scope
                    , movement_type      = "USAGE"
                    , movement_date      = dispense_date
                    , quantity           = take
                    , note               = note
                    , created_by         = username
                )
            )
            remaining_to_deduct -= take

        if record_borrow and remaining_to_deduct > 0:
            session.add(
                STOCK_BORROW_MODEL(
                    department_code      = department_code
                    , medicine_id        = med.id
                    , dispensing_item_id = dispensing_item_id
                    , quantity           = remaining_to_deduct
                    , borrow_date        = dispense_date
                    , note               = note or "Borrowed / out-of-stock usage"
                    , created_by         = username
                )
            )

        return quantity - remaining_to_deduct


    @classmethod
    def _deduct_fefo(
        cls
        , session            : Session
        , department_code    : str
        , med                : MEDICINE_MODEL
        , quantity           : Decimal
        , dispense_date      : datetime
        , dispensing_item_id : UUID
        , note               : Optional[str]
        , username           : str
    ) -> Decimal:
        """Deduct quantity from Daily Stock (small stock) via FEFO.
        Weekly Stock (big stock) was already deducted when stock was transferred into Daily Stock.
        Any DAILY shortfall is recorded in data.stock_borrow."""
        return cls._deduct_fefo_scope(
            session              = session
            , department_code    = department_code
            , med                = med
            , quantity           = quantity
            , dispense_date      = dispense_date
            , dispensing_item_id = dispensing_item_id
            , note               = note
            , username           = username
            , stock_scope        = "DAILY"
            , record_borrow      = True
        )


    @staticmethod
    def _to_response(
        record     : PATIENT_DISPENSING_MODEL
        , user_map : Optional[Dict[str, str]] = None
    ) -> DispensingResponse:
        items = [
            DispensingItemResponse(
                id               = it.id
                , medicine_id    = it.medicine_id
                , medicine_code  = it.medicine.code if it.medicine else None
                , medicine_name  = it.medicine.name if it.medicine else None
                , form_code      = it.medicine.form_code if it.medicine else None
                , dosage         = it.medicine.dosage if it.medicine else None
                , category_code  = it.medicine.category_code if it.medicine else None
                , is_narcotic    = bool(it.medicine.is_narcotic) if it.medicine else False
                , quantity       = it.quantity
                , signature_id   = it.signature_id
                , signature_note = it.signature_note
                , note           = it.note
            )
            for it in record.items
            if it.deleted_datetime is None
        ]
        creator = record.created_by
        p = record.patient if (record.patient and record.patient.deleted_datetime is None) else None
        return DispensingResponse(
            id                 = record.id
            , patient_id       = record.patient_id
            , admission_id     = record.admission_id
            , dispense_date    = record.dispense_date
            , department_code  = record.department_code
            , category_code    = record.category_code
            , patient_no            = record.patient_no
            , patient_name          = p.full_name if p else record.patient_name
            , patient_is_discharged = bool(p.date_out) if p else False
            , age              = p.age if p else record.age
            , sex              = p.sex if p else record.sex
            , diagnostic       = p.diagnostic if p else record.diagnostic
            , address_province = p.pob_province if p else record.address_province
            , shift_code       = record.shift_code
            , payment_code     = record.payment_code
            , doctor_name      = record.doctor_name
            , duty_chief_name  = record.duty_chief_name
            , prepared_by_name = record.prepared_by_name
            , note             = record.note
            , is_auto_assigned = bool(record.is_auto_assigned)
            , auto_confirmed   = bool(record.auto_confirmed)
            , created_by       = creator
            , created_by_name  = (user_map or {}).get(creator, creator) if creator else None
            , status_code      = record.status_code
            , created_datetime = record.created_datetime
            , items            = items
        )


    @staticmethod
    def _line_to_response(
        it         : PATIENT_DISPENSING_ITEM_MODEL
        , user_map : Optional[Dict[str, str]] = None
    ) -> DispensingLineResponse:
        d = it.dispensing
        m = it.medicine
        p = d.patient if (d and d.patient and d.patient.deleted_datetime is None) else None
        creator = it.created_by or (d.created_by if d else None)
        return DispensingLineResponse(
            id                 = it.id
            , dispensing_id    = it.dispensing_id
            , medicine_id      = it.medicine_id
            , medicine_code    = m.code if m else None
            , medicine_name    = m.name if m else None
            , form_code        = m.form_code if m else None
            , dosage           = m.dosage if m else None
            , category_code    = m.category_code if m else None
            , is_narcotic      = bool(m.is_narcotic) if m else False
            , patient_id            = d.patient_id if d else None
            , admission_id          = d.admission_id if d else None
            , patient_name          = p.full_name if p else (d.patient_name if d else "")
            , patient_is_discharged = bool(p.date_out) if p else False
            , sex              = p.sex if p else (d.sex if d else None)
            , age              = p.age if p else (d.age if d else None)
            , diagnostic       = p.diagnostic if p else (d.diagnostic if d else None)
            , address_province = p.pob_province if p else (d.address_province if d else None)
            , dispense_date    = d.dispense_date if d else date.today()
            , quantity         = it.quantity
            , shift_code       = d.shift_code if d else None
            , payment_code     = d.payment_code if d else None
            , doctor_name      = d.doctor_name if d else None
            , note             = it.note or (d.note if d else None)
            , is_auto_assigned = bool(d.is_auto_assigned) if d else False
            , auto_confirmed   = bool(d.auto_confirmed) if d else False
            , created_by       = creator
            , created_by_name  = (user_map or {}).get(creator, creator) if creator else None
            , created_datetime = it.created_datetime
        )


    @staticmethod
    def _resolve_medicines_batch(
        session : Session
        , items : List[DispensingItemInput]
    ) -> List[Tuple[DispensingItemInput, MEDICINE_MODEL]]:
        ids   = {it.medicine_id for it in items if it.medicine_id}
        codes = {it.medicine_code for it in items if not it.medicine_id and it.medicine_code}
        conds = []
        if ids:
            conds.append(MEDICINE_MODEL.id.in_(ids))
        if codes:
            conds.append(MEDICINE_MODEL.code.in_(codes))
        meds = (
            session.query(MEDICINE_MODEL)
            .filter(MEDICINE_MODEL.deleted_datetime.is_(None), or_(*conds))
            .all()
            if conds
            else []
        )
        by_id   = {m.id: m for m in meds}
        by_code = {m.code: m for m in meds}

        resolved: List[Tuple[DispensingItemInput, MEDICINE_MODEL]] = []
        for it in items:
            med = by_id.get(it.medicine_id) if it.medicine_id else by_code.get(it.medicine_code)
            if not med:
                logger.warn(
                    "DispensingService._resolve_medicines_batch: medicine not found"
                    , f"medicine_id: {it.medicine_id}"
                    , f"medicine_code: {it.medicine_code}"
                )
                raise HTTPException(
                    status_code = status.HTTP_404_NOT_FOUND
                    , detail    = f"Medicine not found (id={it.medicine_id}, code={it.medicine_code})."
                )
            resolved.append((it, med))
        return resolved


    @classmethod
    def record_visit(
        cls
        , session  : Session
        , payload  : DispensingVisitCreate
        , username : str
    ) -> DispensingResponse:
        """Atomically record a patient visit's medicines with batched FEFO deduction."""
        patient = (
            session.query(PATIENT_MODEL)
            .filter(
                PATIENT_MODEL.id == payload.patient_id
                , PATIENT_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not patient:
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "Patient not found."
            )
        if patient.date_out is not None:
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "Cannot record usage for a discharged patient. Please re-admit the patient first."
            )

        resolved_items = cls._resolve_medicines_batch(session, payload.items)
        has_narcotic   = any(med.is_narcotic for _, med in resolved_items)

        if has_narcotic and not (payload.doctor_name or "").strip():
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Doctor name is required when dispensing narcotic medicines."
            )

        shift_code = (payload.shift_code or "").strip().upper() or None
        if shift_code:
            shift = (
                session.query(SHIFT_MODEL.id)
                .filter(
                    SHIFT_MODEL.code == shift_code
                    , SHIFT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    , SHIFT_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
            if not shift:
                raise HTTPException(
                    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                    , detail    = "Shift not found or inactive."
                )

        now_utc       = utc_now_naive()
        dispense_date = to_naive_utc(payload.dispense_date) or now_utc
        active_adm    = (
            session.query(PATIENT_ADMISSION_MODEL.id)
            .filter(
                PATIENT_ADMISSION_MODEL.patient_id == patient.id
                , PATIENT_ADMISSION_MODEL.deleted_datetime.is_(None)
            )
            .order_by(PATIENT_ADMISSION_MODEL.admission_no.desc())
            .first()
        )

        # 1. Pre-generate UUIDs to avoid per-item session.flush() round-trips
        record_id   = uuid4()
        primary_cat = resolved_items[0][1].category_code
        record      = PATIENT_DISPENSING_MODEL(
            id                 = record_id
            , patient_id       = patient.id
            , admission_id     = active_adm[0] if active_adm else None
            , dispense_date    = dispense_date
            , department_code  = payload.department_code
            , category_code    = primary_cat
            , patient_name     = patient.full_name
            , age              = patient.age
            , sex              = patient.sex
            , diagnostic       = patient.diagnostic
            , address_province = patient.pob_province
            , shift_code       = shift_code
            , payment_code     = payload.payment_code
            , doctor_name      = payload.doctor_name
            , note             = payload.note
            , created_by       = username
            , created_datetime = now_utc
        )
        session.add(record)

        # 2. Batch-fetch all usable DAILY stock batches for all medicines in 1 query
        unique_med_ids = list({med.id for _, med in resolved_items})
        today          = date.today()
        all_batches    = (
            session.query(STOCK_BATCH_MODEL)
            .filter(
                STOCK_BATCH_MODEL.medicine_id.in_(unique_med_ids)
                , STOCK_BATCH_MODEL.department_code == payload.department_code
                , STOCK_BATCH_MODEL.stock_scope == "DAILY"
                , STOCK_BATCH_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , STOCK_BATCH_MODEL.deleted_datetime.is_(None)
                , STOCK_BATCH_MODEL.remaining_qty > 0
                , or_(
                    STOCK_BATCH_MODEL.expire_date.is_(None)
                    , STOCK_BATCH_MODEL.expire_date >= today
                )
            )
            .order_by(
                STOCK_BATCH_MODEL.medicine_id.asc()
                , STOCK_BATCH_MODEL.expire_date.asc().nullslast()
                , STOCK_BATCH_MODEL.input_date.asc()
                , STOCK_BATCH_MODEL.created_datetime.asc()
            )
            .with_for_update()
            .all()
        )
        batches_by_med: Dict[UUID, List[STOCK_BATCH_MODEL]] = {}
        for b in all_batches:
            batches_by_med.setdefault(b.medicine_id, []).append(b)

        # 3. Create line items + FEFO deduction in memory (0 extra SQL round-trips)
        created_lines   : List[Tuple[PATIENT_DISPENSING_ITEM_MODEL, MEDICINE_MODEL]] = []
        deducted_by_med : Dict[UUID, Decimal]                                        = {}
        for item_in, med in resolved_items:
            line_id = uuid4()
            line    = PATIENT_DISPENSING_ITEM_MODEL(
                id               = line_id
                , dispensing_id  = record_id
                , medicine_id    = med.id
                , quantity       = item_in.quantity
                , signature_id   = item_in.signature_id
                , signature_note = item_in.signature_note
                , note           = item_in.note or payload.note
                , created_by     = username
                , created_datetime = now_utc
            )
            session.add(line)
            created_lines.append((line, med))

            remaining_to_deduct = item_in.quantity
            for b in batches_by_med.get(med.id, []):
                if remaining_to_deduct <= 0:
                    break
                avail = b.remaining_qty or Decimal("0")
                take  = min(avail, remaining_to_deduct)
                if take <= 0:
                    continue
                b.remaining_qty    = avail - take
                b.updated_by       = username
                b.updated_datetime = now_utc
                session.add(
                    STOCK_MOVEMENT_MODEL(
                        department_code      = payload.department_code
                        , medicine_id        = med.id
                        , batch_id           = b.id
                        , dispensing_item_id = line_id
                        , stock_scope        = "DAILY"
                        , movement_type      = "USAGE"
                        , movement_date      = dispense_date
                        , quantity           = take
                        , note               = line.note
                        , created_by         = username
                    )
                )
                remaining_to_deduct -= take

            if remaining_to_deduct > 0:
                session.add(
                    STOCK_BORROW_MODEL(
                        department_code      = payload.department_code
                        , medicine_id        = med.id
                        , dispensing_item_id = line_id
                        , quantity           = remaining_to_deduct
                        , borrow_date        = dispense_date
                        , note               = line.note or "Borrowed / out-of-stock usage"
                        , created_by         = username
                    )
                )

            stock_deducted = item_in.quantity - remaining_to_deduct
            if stock_deducted > 0:
                deducted_by_med[med.id] = deducted_by_med.get(med.id, Decimal("0")) + stock_deducted

        # 4. Batch-sync stock_ledger in 1 query for all deducted medicines
        if deducted_by_med:
            local_stock_date = utc_to_phnom_penh_date(dispense_date)
            existing_ledgers = (
                session.query(STOCK_LEDGER_MODEL)
                .filter(
                    STOCK_LEDGER_MODEL.stock_date == local_stock_date
                    , STOCK_LEDGER_MODEL.department_code == payload.department_code
                    , STOCK_LEDGER_MODEL.medicine_id.in_(list(deducted_by_med.keys()))
                )
                .all()
            )
            ledger_by_med = {lg.medicine_id: lg for lg in existing_ledgers}
            for mid, delta_qty in deducted_by_med.items():
                ledger = ledger_by_med.get(mid)
                if not ledger:
                    session.add(
                        STOCK_LEDGER_MODEL(
                            stock_date        = local_stock_date
                            , department_code = payload.department_code
                            , medicine_id     = mid
                            , opening_qty     = Decimal("0")
                            , added_qty       = Decimal("0")
                            , used_qty        = max(Decimal("0"), delta_qty)
                            , remaining_qty   = Decimal("0") - max(Decimal("0"), delta_qty)
                            , created_by      = username
                        )
                    )
                else:
                    ledger.used_qty = max(Decimal("0"), (ledger.used_qty or Decimal("0")) + delta_qty)
                    ledger.remaining_qty = (
                        (ledger.opening_qty or Decimal("0"))
                        + (ledger.added_qty or Decimal("0"))
                        - ledger.used_qty
                    )
                    ledger.updated_by       = username
                    ledger.updated_datetime = now_utc

        NotificationService.log(
            session
            , action         = "ADD"
            , entity_type    = "DISPENSING"
            , entity_id      = record_id
            , title          = f"Recorded usage for {patient.full_name}"
            , title_kh       = f"បានកត់ត្រាការប្រើប្រាស់ឱសថសម្រាប់ {patient.full_name}"
            , message        = f"{len(resolved_items)} medicine(s) recorded"
            , message_kh     = f"បានកត់ត្រាឱសថចំនួន {len(resolved_items)} មុខ"
            , actor_username = username
        )
        session.commit()
        logger.info(
            "DispensingService.record_visit: created with batched FEFO"
            , f"dispensing_id: {record_id}"
            , f"patient_id: {patient.id}"
            , f"items_count: {len(resolved_items)}"
            , f"username: {username}"
        )

        # 5. Return response directly from in-memory objects (no post-commit re-query)
        return DispensingResponse(
            id                      = record_id
            , patient_id            = patient.id
            , admission_id          = record.admission_id
            , dispense_date         = dispense_date
            , department_code       = payload.department_code
            , category_code         = primary_cat
            , patient_no            = record.patient_no
            , patient_name          = patient.full_name
            , patient_is_discharged = False
            , age                   = patient.age
            , sex                   = patient.sex
            , diagnostic            = patient.diagnostic
            , address_province      = patient.pob_province
            , shift_code            = shift_code
            , payment_code          = payload.payment_code
            , doctor_name           = payload.doctor_name
            , duty_chief_name       = record.duty_chief_name
            , prepared_by_name      = record.prepared_by_name
            , note                  = payload.note
            , is_auto_assigned      = False
            , auto_confirmed        = False
            , created_by            = username
            , created_by_name       = username
            , status_code           = STATUS_CODE_ENUM.ACTIVE.value
            , created_datetime      = now_utc
            , items                 = [
                DispensingItemResponse(
                    id               = line.id
                    , medicine_id    = med.id
                    , medicine_code  = med.code
                    , medicine_name  = med.name
                    , form_code      = med.form_code
                    , dosage         = med.dosage
                    , category_code  = med.category_code
                    , is_narcotic    = bool(med.is_narcotic)
                    , quantity       = line.quantity
                    , signature_id   = line.signature_id
                    , signature_note = line.signature_note
                    , note           = line.note
                )
                for line, med in created_lines
            ]
        )


    @classmethod
    def list_items(
        cls
        , session         : Session
        , start_date      : Optional[date] = None
        , end_date        : Optional[date] = None
        , patient_id      : Optional[UUID] = None
        , medicine_id     : Optional[UUID] = None
        , tabs            : Optional[str]  = None
        , payment_code    : Optional[str]  = None
        , shift_code      : Optional[str]  = None
        , department_code : Optional[str]  = None
        , limit           : int            = 50
        , offset          : int            = 0
        , day_start_time  : Optional[str]  = None
    ) -> Tuple[List[DispensingLineResponse], int]:
        effective_day_start = day_start_time or "00:00"
        query = (
            session.query(PATIENT_DISPENSING_ITEM_MODEL)
            .join(
                PATIENT_DISPENSING_MODEL
                , PATIENT_DISPENSING_ITEM_MODEL.dispensing_id == PATIENT_DISPENSING_MODEL.id
            )
            .join(
                MEDICINE_MODEL
                , PATIENT_DISPENSING_ITEM_MODEL.medicine_id == MEDICINE_MODEL.id
            )
            .options(
                joinedload(PATIENT_DISPENSING_ITEM_MODEL.dispensing).joinedload(PATIENT_DISPENSING_MODEL.patient)
                , joinedload(PATIENT_DISPENSING_ITEM_MODEL.medicine)
            )
            .filter(
                PATIENT_DISPENSING_ITEM_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
            )
        )
        if start_date and end_date:
            s_utc, e_utc = phnom_penh_cutoff_utc_bounds(start_date, end_date, effective_day_start)
            query = query.filter(PATIENT_DISPENSING_MODEL.dispense_date >= s_utc, PATIENT_DISPENSING_MODEL.dispense_date < e_utc)
        elif start_date:
            s_utc, _ = phnom_penh_cutoff_utc_bounds(start_date, None, effective_day_start)
            query = query.filter(PATIENT_DISPENSING_MODEL.dispense_date >= s_utc)
        elif end_date:
            _, e_utc = phnom_penh_cutoff_utc_bounds(end_date, None, effective_day_start)
            query = query.filter(PATIENT_DISPENSING_MODEL.dispense_date < e_utc)
        if patient_id:
            query = query.filter(PATIENT_DISPENSING_MODEL.patient_id == patient_id)
        if medicine_id:
            query = query.filter(PATIENT_DISPENSING_ITEM_MODEL.medicine_id == medicine_id)
        if payment_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.payment_code == payment_code)
        if shift_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.shift_code == shift_code)
        if department_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.department_code == department_code)
        if tabs:
            query = apply_tabs(query, tabs)

        total = query.count()
        rows  = (
            query.order_by(
                PATIENT_DISPENSING_MODEL.dispense_date.desc()
                , PATIENT_DISPENSING_ITEM_MODEL.created_datetime.desc()
            )
            .offset(offset)
            .limit(limit)
            .all()
        )
        usernames = {r.created_by or (r.dispensing.created_by if r.dispensing else None) for r in rows}
        user_map  = cls._user_fullname_map(session, usernames)
        return [cls._line_to_response(r, user_map) for r in rows], total


    @classmethod
    def delete_item(cls, session: Session, item_id: UUID, username: str) -> None:
        """Soft-delete one dispensing line item and restore all FEFO-deducted stock batches."""
        item = (
            session.query(PATIENT_DISPENSING_ITEM_MODEL)
            .options(joinedload(PATIENT_DISPENSING_ITEM_MODEL.dispensing))
            .filter(
                PATIENT_DISPENSING_ITEM_MODEL.id == item_id
                , PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None)
            )
            .with_for_update(of=PATIENT_DISPENSING_ITEM_MODEL)
            .first()
        )
        if not item:
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "Dispensing line item not found."
            )

        now_utc = utc_now_naive()
        # Restore batch remaining quantities from recorded USAGE movements
        movements = (
            session.query(STOCK_MOVEMENT_MODEL)
            .filter(
                STOCK_MOVEMENT_MODEL.dispensing_item_id == item.id
                , STOCK_MOVEMENT_MODEL.movement_type == "USAGE"
                , STOCK_MOVEMENT_MODEL.deleted_datetime.is_(None)
            )
            .with_for_update()
            .all()
        )
        restored_stock = Decimal("0")
        for mv in movements:
            if mv.batch_id:
                if (mv.stock_scope or "DAILY") == "DAILY":
                    restored_stock += mv.quantity or Decimal("0")
                batch = (
                    session.query(STOCK_BATCH_MODEL)
                    .filter(STOCK_BATCH_MODEL.id == mv.batch_id)
                    .with_for_update()
                    .first()
                )
                if batch:
                    batch.remaining_qty    = (batch.remaining_qty or Decimal("0")) + (mv.quantity or Decimal("0"))
                    batch.updated_by       = username
                    batch.updated_datetime = now_utc
            mv.status_code      = STATUS_CODE_ENUM.DELETED.value
            mv.deleted_by       = username
            mv.deleted_datetime = now_utc

        borrows = (
            session.query(STOCK_BORROW_MODEL)
            .filter(
                STOCK_BORROW_MODEL.dispensing_item_id == item.id
                , STOCK_BORROW_MODEL.deleted_datetime.is_(None)
            )
            .with_for_update()
            .all()
        )
        for sb in borrows:
            sb.status_code      = STATUS_CODE_ENUM.DELETED.value
            sb.deleted_by       = username
            sb.deleted_datetime = now_utc

        if item.dispensing and restored_stock > 0:
            cls._sync_stock_usage(
                session           = session
                , stock_date      = item.dispensing.dispense_date
                , department_code = item.dispensing.department_code
                , medicine_id     = item.medicine_id
                , delta_qty       = -restored_stock
                , username        = username
            )

        item.status_code      = STATUS_CODE_ENUM.DELETED.value
        item.deleted_by       = username
        item.deleted_datetime = now_utc
        session.flush()

        # If parent dispensing has no remaining active items, soft-delete parent as well
        if item.dispensing:
            active_siblings = (
                session.query(PATIENT_DISPENSING_ITEM_MODEL.id)
                .filter(
                    PATIENT_DISPENSING_ITEM_MODEL.dispensing_id == item.dispensing_id
                    , PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None)
                )
                .count()
            )
            if active_siblings == 0:
                item.dispensing.status_code      = STATUS_CODE_ENUM.DELETED.value
                item.dispensing.deleted_by       = username
                item.dispensing.deleted_datetime = now_utc

        patient_label = item.dispensing.patient_name if item.dispensing else "Patient"
        med_label     = item.medicine.name if item.medicine else "Medicine"
        NotificationService.log(
            session
            , action         = "DELETE"
            , entity_type    = "DISPENSING"
            , entity_id      = item.id
            , title          = f"Deleted usage: {med_label} ({patient_label})"
            , title_kh       = f"បានលុបការប្រើប្រាស់៖ {med_label} ({patient_label})"
            , message        = f"Restored qty {item.quantity} to stock"
            , message_kh     = f"បានបញ្ចូលចំនួន {item.quantity} ទៅស្តុកវិញ"
            , actor_username = username
        )
        session.commit()
        logger.info(
            "DispensingService.delete_item: soft-deleted and restored stock"
            , f"item_id: {item_id}"
            , f"movements_restored: {len(movements)}"
            , f"username: {username}"
        )


    @classmethod
    def update_item(
        cls
        , session  : Session
        , item_id  : UUID
        , payload  : DispensingItemUpdate
        , username : str
    ) -> DispensingLineResponse:
        """Update one dispensing line quantity (adjusting FEFO stock & ledger) and confirm auto-assigned row."""
        item = (
            session.query(PATIENT_DISPENSING_ITEM_MODEL)
            .options(
                joinedload(PATIENT_DISPENSING_ITEM_MODEL.dispensing).joinedload(PATIENT_DISPENSING_MODEL.patient)
                , joinedload(PATIENT_DISPENSING_ITEM_MODEL.medicine)
            )
            .filter(
                PATIENT_DISPENSING_ITEM_MODEL.id == item_id
                , PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None)
            )
            .with_for_update(of=PATIENT_DISPENSING_ITEM_MODEL)
            .first()
        )
        if not item or not item.dispensing:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Dispensing line item not found.")

        old_qty = item.quantity or Decimal("0")
        new_qty = payload.quantity
        now_utc = utc_now_naive()
        old_med_name = item.medicine.name if item.medicine else "Medicine"
        med_changed  = bool(payload.medicine_id and payload.medicine_id != item.medicine_id)

        if med_changed:
            new_med = (
                session.query(MEDICINE_MODEL)
                .filter(
                    MEDICINE_MODEL.id == payload.medicine_id
                    , MEDICINE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    , MEDICINE_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
            if not new_med:
                raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Replacement medicine not found or inactive.")

            # Restore full old medicine movements & ledger
            old_movements = (
                session.query(STOCK_MOVEMENT_MODEL)
                .filter(
                    STOCK_MOVEMENT_MODEL.dispensing_item_id == item.id
                    , STOCK_MOVEMENT_MODEL.movement_type == "USAGE"
                    , STOCK_MOVEMENT_MODEL.deleted_datetime.is_(None)
                )
                .with_for_update()
                .all()
            )
            old_stock_used = Decimal("0")
            for mv in old_movements:
                if mv.batch_id:
                    if (mv.stock_scope or "DAILY") == "DAILY":
                        old_stock_used += mv.quantity or Decimal("0")
                    batch = (
                        session.query(STOCK_BATCH_MODEL)
                        .filter(STOCK_BATCH_MODEL.id == mv.batch_id)
                        .with_for_update()
                        .first()
                    )
                    if batch:
                        batch.remaining_qty    = (batch.remaining_qty or Decimal("0")) + (mv.quantity or Decimal("0"))
                        batch.updated_by       = username
                        batch.updated_datetime = now_utc
                mv.status_code      = STATUS_CODE_ENUM.DELETED.value
                mv.deleted_by       = username
                mv.deleted_datetime = now_utc

            old_borrows = (
                session.query(STOCK_BORROW_MODEL)
                .filter(
                    STOCK_BORROW_MODEL.dispensing_item_id == item.id
                    , STOCK_BORROW_MODEL.deleted_datetime.is_(None)
                )
                .with_for_update()
                .all()
            )
            for sb in old_borrows:
                sb.status_code      = STATUS_CODE_ENUM.DELETED.value
                sb.deleted_by       = username
                sb.deleted_datetime = now_utc

            if old_stock_used > 0:
                cls._sync_stock_usage(
                    session           = session
                    , stock_date      = item.dispensing.dispense_date
                    , department_code = item.dispensing.department_code
                    , medicine_id     = item.medicine_id
                    , delta_qty       = -old_stock_used
                    , username        = username
                )

            item.medicine_id = new_med.id
            item.medicine    = new_med
            new_stock_deducted = cls._deduct_fefo(
                session              = session
                , department_code    = item.dispensing.department_code
                , med                = new_med
                , quantity           = new_qty
                , dispense_date      = item.dispensing.dispense_date
                , dispensing_item_id = item.id
                , note               = payload.note if payload.note is not None else item.note
                , username           = username
            )
            if new_stock_deducted > 0:
                cls._sync_stock_usage(
                    session           = session
                    , stock_date      = item.dispensing.dispense_date
                    , department_code = item.dispensing.department_code
                    , medicine_id     = new_med.id
                    , delta_qty       = new_stock_deducted
                    , username        = username
                )
        else:
            delta = new_qty - old_qty
            if delta > 0:
                added_stock_deducted = cls._deduct_fefo(
                    session              = session
                    , department_code    = item.dispensing.department_code
                    , med                = item.medicine
                    , quantity           = delta
                    , dispense_date      = item.dispensing.dispense_date
                    , dispensing_item_id = item.id
                    , note               = payload.note if payload.note is not None else item.note
                    , username           = username
                )
                if added_stock_deducted > 0:
                    cls._sync_stock_usage(
                        session           = session
                        , stock_date      = item.dispensing.dispense_date
                        , department_code = item.dispensing.department_code
                        , medicine_id     = item.medicine_id
                        , delta_qty       = added_stock_deducted
                        , username        = username
                    )
            elif delta < 0:
                to_restore = -delta
                borrows    = (
                    session.query(STOCK_BORROW_MODEL)
                    .filter(
                        STOCK_BORROW_MODEL.dispensing_item_id == item.id
                        , STOCK_BORROW_MODEL.deleted_datetime.is_(None)
                    )
                    .order_by(STOCK_BORROW_MODEL.created_datetime.desc())
                    .with_for_update()
                    .all()
                )
                for sb in borrows:
                    if to_restore <= 0:
                        break
                    sb_qty    = sb.quantity or Decimal("0")
                    give_back = min(sb_qty, to_restore)
                    if give_back <= 0:
                        continue
                    if give_back >= sb_qty:
                        sb.status_code      = STATUS_CODE_ENUM.DELETED.value
                        sb.deleted_by       = username
                        sb.deleted_datetime = now_utc
                    else:
                        sb.quantity         = sb_qty - give_back
                        sb.updated_by       = username
                        sb.updated_datetime = now_utc
                    to_restore -= give_back

                restored_stock = Decimal("0")
                if to_restore > 0:
                    daily_movements = (
                        session.query(STOCK_MOVEMENT_MODEL)
                        .filter(
                            STOCK_MOVEMENT_MODEL.dispensing_item_id == item.id
                            , STOCK_MOVEMENT_MODEL.stock_scope == "DAILY"
                            , STOCK_MOVEMENT_MODEL.movement_type == "USAGE"
                            , STOCK_MOVEMENT_MODEL.deleted_datetime.is_(None)
                        )
                        .order_by(STOCK_MOVEMENT_MODEL.created_datetime.desc())
                        .with_for_update()
                        .all()
                    )
                    for mv in daily_movements:
                        if to_restore <= 0:
                            break
                        mv_qty = mv.quantity or Decimal("0")
                        give_back = min(mv_qty, to_restore)
                        if give_back <= 0:
                            continue
                        if mv.batch_id:
                            restored_stock += give_back
                            batch = (
                                session.query(STOCK_BATCH_MODEL)
                                .filter(STOCK_BATCH_MODEL.id == mv.batch_id)
                                .with_for_update()
                                .first()
                            )
                            if batch:
                                batch.remaining_qty    = (batch.remaining_qty or Decimal("0")) + give_back
                                batch.updated_by       = username
                                batch.updated_datetime = now_utc
                        if give_back >= mv_qty:
                            mv.status_code      = STATUS_CODE_ENUM.DELETED.value
                            mv.deleted_by       = username
                            mv.deleted_datetime = now_utc
                        else:
                            mv.quantity         = mv_qty - give_back
                            mv.updated_by       = username
                            mv.updated_datetime = now_utc
                        to_restore -= give_back

                # Restore WEEKLY pool separately so total WEEKLY deduction matches min(deducted, new_qty)
                weekly_movements = (
                    session.query(STOCK_MOVEMENT_MODEL)
                    .filter(
                        STOCK_MOVEMENT_MODEL.dispensing_item_id == item.id
                        , STOCK_MOVEMENT_MODEL.stock_scope == "WEEKLY"
                        , STOCK_MOVEMENT_MODEL.movement_type == "USAGE"
                        , STOCK_MOVEMENT_MODEL.deleted_datetime.is_(None)
                    )
                    .order_by(STOCK_MOVEMENT_MODEL.created_datetime.desc())
                    .with_for_update()
                    .all()
                )
                weekly_deducted = sum((m.quantity or Decimal("0")) for m in weekly_movements)
                to_restore_weekly = max(Decimal("0"), weekly_deducted - new_qty)
                for mv in weekly_movements:
                    if to_restore_weekly <= 0:
                        break
                    mv_qty = mv.quantity or Decimal("0")
                    give_back = min(mv_qty, to_restore_weekly)
                    if give_back <= 0:
                        continue
                    if mv.batch_id:
                        batch = (
                            session.query(STOCK_BATCH_MODEL)
                            .filter(STOCK_BATCH_MODEL.id == mv.batch_id)
                            .with_for_update()
                            .first()
                        )
                        if batch:
                            batch.remaining_qty    = (batch.remaining_qty or Decimal("0")) + give_back
                            batch.updated_by       = username
                            batch.updated_datetime = now_utc
                    if give_back >= mv_qty:
                        mv.status_code      = STATUS_CODE_ENUM.DELETED.value
                        mv.deleted_by       = username
                        mv.deleted_datetime = now_utc
                    else:
                        mv.quantity         = mv_qty - give_back
                        mv.updated_by       = username
                        mv.updated_datetime = now_utc
                    to_restore_weekly -= give_back

                if restored_stock > 0:
                    cls._sync_stock_usage(
                        session           = session
                        , stock_date      = item.dispensing.dispense_date
                        , department_code = item.dispensing.department_code
                        , medicine_id     = item.medicine_id
                        , delta_qty       = -restored_stock
                        , username        = username
                    )

        item.quantity         = new_qty
        if payload.note is not None:
            item.note = payload.note
        item.updated_by       = username
        item.updated_datetime = now_utc

        if payload.shift_code is not None:
            sc = payload.shift_code.strip().upper() or None
            if sc:
                shift = (
                    session.query(SHIFT_MODEL.id)
                    .filter(
                        SHIFT_MODEL.code == sc
                        , SHIFT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                        , SHIFT_MODEL.deleted_datetime.is_(None)
                    )
                    .first()
                )
                if not shift:
                    raise HTTPException(
                        status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                        , detail    = "Shift not found or inactive."
                    )
            item.dispensing.shift_code       = sc
            item.dispensing.updated_by       = username
            item.dispensing.updated_datetime = now_utc

        if payload.payment_code is not None:
            item.dispensing.payment_code     = payload.payment_code.strip().upper() or None
            item.dispensing.updated_by       = username
            item.dispensing.updated_datetime = now_utc

        if payload.doctor_name is not None:
            item.dispensing.doctor_name      = payload.doctor_name.strip() or None
            item.dispensing.updated_by       = username
            item.dispensing.updated_datetime = now_utc

        if item.medicine and item.medicine.is_narcotic and not (item.dispensing.doctor_name or "").strip():
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Doctor name is required when dispensing narcotic medicines."
            )

        if item.dispensing.is_auto_assigned and not item.dispensing.auto_confirmed:
            item.dispensing.auto_confirmed   = True
            item.dispensing.updated_by       = username
            item.dispensing.updated_datetime = now_utc

        med_label = item.medicine.name if item.medicine else "Medicine"
        msg_en    = f"Changed from {old_med_name} ({old_qty}) to {med_label} ({new_qty})" if med_changed else f"Quantity changed from {old_qty} to {new_qty}"
        msg_kh    = f"បានប្តូរពី {old_med_name} ({old_qty}) ទៅ {med_label} ({new_qty})" if med_changed else f"បានកែប្រែចំនួនពី {old_qty} ទៅ {new_qty}"
        NotificationService.log(
            session
            , action         = "UPDATE"
            , entity_type    = "DISPENSING"
            , entity_id      = item.id
            , title          = f"Updated usage: {med_label} ({item.dispensing.patient_name})"
            , title_kh       = f"បានកែប្រែការប្រើប្រាស់៖ {med_label} ({item.dispensing.patient_name})"
            , message        = msg_en
            , message_kh     = msg_kh
            , actor_username = username
        )
        session.commit()
        session.refresh(item)
        user_map = cls._user_fullname_map(session, {item.created_by, item.dispensing.created_by})
        return cls._line_to_response(item, user_map)


    @staticmethod
    def _day_start_time(session: Session, report_code: str = "DAILY_USAGE") -> str:
        for code in (report_code, "DAILY_USAGE") if report_code != "DAILY_USAGE" else ("DAILY_USAGE",):
            row = (
                session.query(REPORT_TYPE_MODEL.day_start_time)
                .filter(
                    REPORT_TYPE_MODEL.code == code
                    , REPORT_TYPE_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
            if row and row[0]:
                return row[0]
        return "00:00"


    @staticmethod
    def _is_auto_assign_enabled(session: Session) -> bool:
        try:
            row = (
                session.query(APP_SETTING_MODEL.value)
                .filter(
                    APP_SETTING_MODEL.key == "auto_assign_daily_usage"
                    , APP_SETTING_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
            if row and row[0] is not None:
                return str(row[0]).strip().lower() in ("true", "1", "yes", "on")
        except Exception:
            session.rollback()
        return True

    @classmethod
    def auto_assign_status(
        cls
        , session         : Session
        , target_date     : Optional[date] = None
        , department_code : Optional[str]  = None
    ) -> dict:
        day_start      = cls._day_start_time(session)
        actual_today   = utc_to_phnom_penh_report_date(utc_now_naive(), day_start)
        today_d        = min(target_date, actual_today) if target_date else actual_today
        prev_d         = today_d - timedelta(days=1)
        t_start, t_end = phnom_penh_cutoff_utc_bounds(today_d, today_d, day_start)
        y_start, y_end = phnom_penh_cutoff_utc_bounds(prev_d, prev_d, day_start)

        query = (
            session.query(PATIENT_DISPENSING_MODEL)
            .filter(
                PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.dispense_date >= t_start
                , PATIENT_DISPENSING_MODEL.dispense_date < t_end
                , PATIENT_DISPENSING_MODEL.is_auto_assigned.is_(True)
                , PATIENT_DISPENSING_MODEL.auto_confirmed.is_(False)
            )
        )
        if department_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.department_code == department_code)
        unconfirmed = query.order_by(PATIENT_DISPENSING_MODEL.patient_name).all()

        # Preview how many admitted patients would be copied from prev_d -> today_d
        day_patient_ids = {
            row[0]
            for row in session.query(PATIENT_DISPENSING_MODEL.patient_id)
            .filter(
                PATIENT_DISPENSING_MODEL.patient_id.isnot(None)
                , PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.dispense_date >= t_start
                , PATIENT_DISPENSING_MODEL.dispense_date < t_end
            )
            .distinct()
            .all()
        }
        active_patients = (
            session.query(PATIENT_MODEL.id, PATIENT_MODEL.full_name)
            .filter(
                PATIENT_MODEL.date_out.is_(None)
                , PATIENT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_MODEL.deleted_datetime.is_(None)
                , PATIENT_MODEL.date_in < t_end
            )
            .all()
        )
        already_recorded_count = sum(1 for p_id, _ in active_patients if p_id in day_patient_ids)
        eligible_ids           = [p_id for p_id, _ in active_patients if p_id not in day_patient_ids]
        eligible_by_patient    : Dict[UUID, dict] = {}
        eligible_item_count    = 0

        if eligible_ids:
            y_query = (
                session.query(PATIENT_DISPENSING_MODEL)
                .options(joinedload(PATIENT_DISPENSING_MODEL.items).joinedload(PATIENT_DISPENSING_ITEM_MODEL.medicine))
                .filter(
                    PATIENT_DISPENSING_MODEL.patient_id.in_(eligible_ids)
                    , PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                    , PATIENT_DISPENSING_MODEL.dispense_date >= y_start
                    , PATIENT_DISPENSING_MODEL.dispense_date < y_end
                )
            )
            if department_code:
                y_query = y_query.filter(PATIENT_DISPENSING_MODEL.department_code == department_code)
            for src in y_query.all():
                cnt = sum(
                    1
                    for it in src.items
                    if it.deleted_datetime is None
                    and it.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    and it.medicine is not None
                    and it.medicine.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    and it.medicine.deleted_datetime is None
                )
                if cnt <= 0 or not src.patient_id:
                    continue
                eligible_item_count += cnt
                entry = eligible_by_patient.get(src.patient_id)
                if entry:
                    entry["item_count"] += cnt
                else:
                    eligible_by_patient[src.patient_id] = {
                        "patient_id": str(src.patient_id),
                        "patient_name": src.patient_name,
                        "item_count": cnt,
                    }

        eligible_patients = sorted(eligible_by_patient.values(), key = lambda x: (x["patient_name"] or "").lower())

        return {
            "enabled": cls._is_auto_assign_enabled(session),
            "source_date": str(prev_d),
            "target_date": str(today_d),
            "eligible_patient_count": len(eligible_patients),
            "eligible_item_count": eligible_item_count,
            "already_recorded_count": already_recorded_count,
            "eligible_patients": eligible_patients,
            "pending_review_count": len(unconfirmed),
            "unconfirmed": [
                {
                    "dispensing_id": str(r.id),
                    "patient_id": str(r.patient_id) if r.patient_id else None,
                    "patient_name": r.patient_name,
                }
                for r in unconfirmed
            ],
        }


    @classmethod
    def auto_assign_daily_usage(
        cls
        , session         : Session
        , username        : str
        , target_date     : Optional[date] = None
        , department_code : Optional[str]  = None
        , force           : bool           = False
    ) -> dict:
        """
        Copy yesterday's dispensing (`target_date - 1` -> `target_date`) for active non-discharged
        patients (`date_out IS NULL`) who do not yet have any dispensing record on `target_date`.
        When `force=False` (background scheduler), respects `base_data.app_setting.auto_assign_daily_usage`.
        """
        day_start    = cls._day_start_time(session)
        actual_today = utc_to_phnom_penh_report_date(utc_now_naive(), day_start)
        day_d        = min(target_date, actual_today) if target_date else actual_today

        if not force and not cls._is_auto_assign_enabled(session):
            status_info = cls.auto_assign_status(session, day_d, department_code)
            return {
                "assigned_days": [],
                "created_count": 0,
                "patient_count": 0,
                "skipped": [],
                **status_info,
            }

        prev_d         = day_d - timedelta(days=1)
        t_start, t_end = phnom_penh_cutoff_utc_bounds(day_d, day_d, day_start)
        y_start, y_end = phnom_penh_cutoff_utc_bounds(prev_d, prev_d, day_start)

        day_patient_ids = {
            row[0]
            for row in session.query(PATIENT_DISPENSING_MODEL.patient_id)
            .filter(
                PATIENT_DISPENSING_MODEL.patient_id.isnot(None)
                , PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.dispense_date >= t_start
                , PATIENT_DISPENSING_MODEL.dispense_date < t_end
            )
            .distinct()
            .all()
        }

        active_patients = (
            session.query(PATIENT_MODEL)
            .filter(
                PATIENT_MODEL.date_out.is_(None)
                , PATIENT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_MODEL.deleted_datetime.is_(None)
                , PATIENT_MODEL.date_in < t_end
            )
            .all()
        )
        eligible_ids = [p.id for p in active_patients if p.id not in day_patient_ids]

        created_count    = 0
        touched_patients = set()
        skipped          = []

        if eligible_ids:
            y_query = (
                session.query(PATIENT_DISPENSING_MODEL)
                .options(joinedload(PATIENT_DISPENSING_MODEL.items).joinedload(PATIENT_DISPENSING_ITEM_MODEL.medicine))
                .filter(
                    PATIENT_DISPENSING_MODEL.patient_id.in_(eligible_ids)
                    , PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                    , PATIENT_DISPENSING_MODEL.dispense_date >= y_start
                    , PATIENT_DISPENSING_MODEL.dispense_date < y_end
                )
                .order_by(PATIENT_DISPENSING_MODEL.dispense_date.asc())
            )
            if department_code:
                y_query = y_query.filter(PATIENT_DISPENSING_MODEL.department_code == department_code)
            prev_records = y_query.all()

            now_utc     = utc_now_naive()
            dispense_dt = now_utc if (day_d == actual_today and t_start <= now_utc < t_end) else (t_start + timedelta(minutes=1))

            for src in prev_records:
                active_items = [it for it in src.items if it.deleted_datetime is None and it.status_code == STATUS_CODE_ENUM.ACTIVE.value]
                if not active_items:
                    continue

                usable_items = []
                for it in active_items:
                    med = it.medicine
                    if not med or med.status_code != STATUS_CODE_ENUM.ACTIVE.value or med.deleted_datetime is not None:
                        continue
                    usable_items.append((it, med))

                if not usable_items:
                    continue

                new_rec = PATIENT_DISPENSING_MODEL(
                    patient_id             = src.patient_id
                    , admission_id         = src.admission_id
                    , dispense_date        = dispense_dt
                    , department_code      = src.department_code
                    , category_code        = usable_items[0][1].category_code
                    , patient_name         = src.patient_name
                    , age                  = src.age
                    , sex                  = src.sex
                    , diagnostic           = src.diagnostic
                    , address_province     = src.address_province
                    , shift_code           = src.shift_code
                    , payment_code         = src.payment_code
                    , doctor_name          = src.doctor_name
                    , note                 = "Auto-assigned from previous day"
                    , is_auto_assigned     = True
                    , auto_confirmed       = False
                    , source_dispensing_id = src.id
                    , created_by           = username
                )
                session.add(new_rec)
                session.flush()

                for it, med in usable_items:
                    new_line = PATIENT_DISPENSING_ITEM_MODEL(
                        dispensing_id = new_rec.id
                        , medicine_id = med.id
                        , quantity    = it.quantity
                        , note        = "Auto-assigned from previous day"
                        , created_by  = username
                    )
                    session.add(new_line)
                    session.flush()
                    stock_deducted = cls._deduct_fefo(
                        session              = session
                        , department_code    = src.department_code
                        , med                = med
                        , quantity           = it.quantity
                        , dispense_date      = dispense_dt
                        , dispensing_item_id = new_line.id
                        , note               = new_line.note
                        , username           = username
                    )
                    if stock_deducted > 0:
                        cls._sync_stock_usage(
                            session           = session
                            , stock_date      = dispense_dt
                            , department_code = src.department_code
                            , medicine_id     = med.id
                            , delta_qty       = stock_deducted
                            , username        = username
                        )
                    created_count += 1

                if src.patient_id:
                    touched_patients.add(src.patient_id)

        if created_count > 0:
            NotificationService.log(
                session
                , action         = "AUTO_ASSIGN"
                , entity_type    = "DISPENSING"
                , title          = f"Auto-assigned usage for {len(touched_patients)} patient(s)"
                , title_kh       = f"បានកត់ត្រាការប្រើប្រាស់ស្វ័យប្រវត្តិសម្រាប់អ្នកជំងឺ {len(touched_patients)} នាក់"
                , message        = f"{created_count} medicine item(s) copied from {prev_d} to {day_d}"
                , message_kh     = f"បានចម្លងឱសថ {created_count} មុខពីថ្ងៃ {prev_d} មកថ្ងៃ {day_d}"
                , actor_username = username
            )
        session.commit()
        status_info = cls.auto_assign_status(session, day_d, department_code)
        return {
            "assigned_days": [str(day_d)] if created_count > 0 else [],
            "created_count": created_count,
            "patient_count": len(touched_patients),
            "skipped": skipped,
            **status_info,
        }


    @classmethod
    def confirm_auto_assigned(
        cls
        , session         : Session
        , username        : str
        , dispensing_ids  : Optional[List[UUID]] = None
        , confirm_all     : bool                 = False
        , target_date     : Optional[date]       = None
        , department_code : Optional[str]        = None
    ) -> dict:
        day_start      = cls._day_start_time(session)
        actual_today   = utc_to_phnom_penh_report_date(utc_now_naive(), day_start)
        today_d        = min(target_date, actual_today) if target_date else actual_today
        t_start, t_end = phnom_penh_cutoff_utc_bounds(today_d, today_d, day_start)

        query = session.query(PATIENT_DISPENSING_MODEL).filter(
            PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
            , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
            , PATIENT_DISPENSING_MODEL.is_auto_assigned.is_(True)
            , PATIENT_DISPENSING_MODEL.auto_confirmed.is_(False)
        )
        if department_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.department_code == department_code)
        if dispensing_ids:
            query = query.filter(PATIENT_DISPENSING_MODEL.id.in_(dispensing_ids))
        elif confirm_all:
            query = query.filter(
                PATIENT_DISPENSING_MODEL.dispense_date >= t_start
                , PATIENT_DISPENSING_MODEL.dispense_date < t_end
            )
        else:
            return {"confirmed": 0}

        now_utc = utc_now_naive()
        rows    = query.all()
        for r in rows:
            r.auto_confirmed   = True
            r.updated_by       = username
            r.updated_datetime = now_utc
        if rows:
            NotificationService.log(
                session
                , action         = "UPDATE"
                , entity_type    = "DISPENSING"
                , title          = f"Confirmed auto-assigned usage ({len(rows)} record(s))"
                , title_kh       = f"បានបញ្ជាក់ការប្រើប្រាស់ស្វ័យប្រវត្តិ ({len(rows)} កំណត់ត្រា)"
                , actor_username = username
            )
        session.commit()
        return {"confirmed": len(rows)}


    @classmethod
    def create_dispensing(
        cls
        , session  : Session
        , payload  : DispensingCreate
        , username : str
    ) -> DispensingResponse:
        patient_name     = payload.patient_name
        age              = payload.age
        sex              = payload.sex
        diagnostic       = payload.diagnostic
        address_province = payload.address_province

        if payload.patient_id:
            p = (
                session.query(PATIENT_MODEL)
                .filter(
                    PATIENT_MODEL.id == payload.patient_id
                    , PATIENT_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
            if not p:
                raise HTTPException(
                    status_code = status.HTTP_404_NOT_FOUND
                    , detail    = "Patient not found."
                )
            if p.date_out is not None:
                raise HTTPException(
                    status_code = status.HTTP_400_BAD_REQUEST
                    , detail    = "Cannot record usage for a discharged patient. Please re-admit the patient first."
                )
            patient_name     = patient_name or p.full_name
            age              = age or p.age
            sex              = sex or p.sex
            diagnostic       = diagnostic or p.diagnostic
            address_province = address_province or p.pob_province

        if not patient_name:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Either patient_id or patient_name must be provided."
            )

        dispense_dt = to_naive_utc(payload.dispense_date) or utc_now_naive()
        record = PATIENT_DISPENSING_MODEL(
            patient_id         = payload.patient_id
            , dispense_date    = dispense_dt
            , department_code  = payload.department_code
            , category_code    = payload.category_code
            , patient_no       = payload.patient_no
            , patient_name     = patient_name
            , age              = age
            , sex              = sex
            , diagnostic       = diagnostic
            , address_province = address_province
            , shift_code       = payload.shift_code
            , payment_code     = payload.payment_code
            , doctor_name      = payload.doctor_name
            , duty_chief_name  = payload.duty_chief_name
            , prepared_by_name = payload.prepared_by_name
            , note             = payload.note
            , created_by       = username
        )
        session.add(record)
        session.flush()

        for item_in in payload.items:
            med  = cls._resolve_medicine(session, item_in)
            item = PATIENT_DISPENSING_ITEM_MODEL(
                dispensing_id    = record.id
                , medicine_id    = med.id
                , quantity       = item_in.quantity
                , signature_id   = item_in.signature_id
                , signature_note = item_in.signature_note
                , note           = item_in.note
                , created_by     = username
            )
            session.add(item)
            if payload.sync_stock_ledger:
                cls._sync_stock_usage(
                    session           = session
                    , stock_date      = dispense_dt
                    , department_code = payload.department_code
                    , medicine_id     = med.id
                    , delta_qty       = item_in.quantity
                    , username        = username
                )

        session.commit()
        logger.info(
            "DispensingService.create_dispensing: created"
            , f"dispensing_id: {record.id}"
            , f"department_code: {payload.department_code}"
            , f"items_count: {len(payload.items)}"
            , f"username: {username}"
        )
        return cls.get_dispensing(session, record.id)


    @classmethod
    def list_dispensing(
        cls
        , session         : Session
        , start_date      : Optional[date] = None
        , end_date        : Optional[date] = None
        , patient_id      : Optional[UUID] = None
        , medicine_id     : Optional[UUID] = None
        , tabs            : Optional[str]  = None
        , category_code   : Optional[str]  = None
        , payment_code    : Optional[str]  = None
        , shift_code      : Optional[str]  = None
        , department_code : Optional[str]  = None
        , limit           : int            = 100
        , offset          : int            = 0
        , day_start_time  : Optional[str]  = None
    ) -> Tuple[List[DispensingResponse], int]:
        effective_day_start = day_start_time or "00:00"
        query = (
            session.query(PATIENT_DISPENSING_MODEL)
            .options(
                joinedload(PATIENT_DISPENSING_MODEL.patient)
                , selectinload(PATIENT_DISPENSING_MODEL.items).joinedload(PATIENT_DISPENSING_ITEM_MODEL.medicine)
            )
            .filter(
                PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.items.any(
                    (PATIENT_DISPENSING_ITEM_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
                    & PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None)
                )
            )
        )
        if start_date and end_date:
            s_utc, e_utc = phnom_penh_cutoff_utc_bounds(start_date, end_date, effective_day_start)
            query = query.filter(PATIENT_DISPENSING_MODEL.dispense_date >= s_utc, PATIENT_DISPENSING_MODEL.dispense_date < e_utc)
        elif start_date:
            s_utc, _ = phnom_penh_cutoff_utc_bounds(start_date, None, effective_day_start)
            query = query.filter(PATIENT_DISPENSING_MODEL.dispense_date >= s_utc)
        elif end_date:
            _, e_utc = phnom_penh_cutoff_utc_bounds(end_date, None, effective_day_start)
            query = query.filter(PATIENT_DISPENSING_MODEL.dispense_date < e_utc)
        if patient_id:
            query = query.filter(PATIENT_DISPENSING_MODEL.patient_id == patient_id)
        if medicine_id:
            query = query.filter(
                PATIENT_DISPENSING_MODEL.items.any(
                    (PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None))
                    & (PATIENT_DISPENSING_ITEM_MODEL.medicine_id == medicine_id)
                )
            )
        if tabs:
            cond = tab_condition(tabs)
            if cond is not None:
                query = query.filter(
                    PATIENT_DISPENSING_MODEL.items.any(
                        (PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None))
                        & PATIENT_DISPENSING_ITEM_MODEL.medicine.has(cond)
                    )
                )
        if category_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.category_code == category_code)
        if payment_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.payment_code == payment_code)
        if shift_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.shift_code == shift_code)
        if department_code:
            query = query.filter(PATIENT_DISPENSING_MODEL.department_code == department_code)

        total = query.count()
        rows = (
            query.order_by(
                PATIENT_DISPENSING_MODEL.dispense_date.desc()
                , PATIENT_DISPENSING_MODEL.created_datetime.desc()
            )
            .offset(offset)
            .limit(limit)
            .all()
        )
        usernames = {r.created_by for r in rows if r.created_by}
        user_map = cls._user_fullname_map(session, usernames)
        return [cls._to_response(r, user_map) for r in rows], total


    @classmethod
    def get_dispensing(cls, session: Session, dispensing_id: UUID) -> DispensingResponse:
        record = (
            session.query(PATIENT_DISPENSING_MODEL)
            .options(
                joinedload(PATIENT_DISPENSING_MODEL.patient)
                , joinedload(PATIENT_DISPENSING_MODEL.items).joinedload(PATIENT_DISPENSING_ITEM_MODEL.medicine)
            )
            .filter(
                PATIENT_DISPENSING_MODEL.id == dispensing_id
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not record:
            logger.warn(
                "DispensingService.get_dispensing: not found"
                , f"dispensing_id: {dispensing_id}"
            )
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "Dispensing record not found."
            )
        return cls._to_response(record)


    @classmethod
    def update_dispensing(
        cls
        , session       : Session
        , dispensing_id : UUID
        , payload       : DispensingUpdate
        , username      : str
    ) -> DispensingResponse:
        record = (
            session.query(PATIENT_DISPENSING_MODEL)
            .filter(
                PATIENT_DISPENSING_MODEL.id == dispensing_id
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not record:
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "Dispensing record not found."
            )

        data = payload.model_dump(exclude_unset = True, exclude = {"items"})
        for k, v in data.items():
            setattr(record, k, v)
        record.updated_by       = username
        record.updated_datetime = utc_now_naive()

        if payload.items is not None:
            old_items = (
                session.query(PATIENT_DISPENSING_ITEM_MODEL)
                .filter(
                    PATIENT_DISPENSING_ITEM_MODEL.dispensing_id == record.id
                    , PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None)
                )
                .all()
            )
            for old_item in old_items:
                cls._sync_stock_usage(
                    session           = session
                    , stock_date      = record.dispense_date
                    , department_code = record.department_code
                    , medicine_id     = old_item.medicine_id
                    , delta_qty       = -(old_item.quantity or Decimal("0"))
                    , username        = username
                )
                session.delete(old_item)

            for item_in in payload.items:
                med = cls._resolve_medicine(session, item_in)
                session.add(
                    PATIENT_DISPENSING_ITEM_MODEL(
                        dispensing_id    = record.id
                        , medicine_id    = med.id
                        , quantity       = item_in.quantity
                        , signature_id   = item_in.signature_id
                        , signature_note = item_in.signature_note
                        , note           = item_in.note
                        , created_by     = username
                    )
                )
                cls._sync_stock_usage(
                    session           = session
                    , stock_date      = record.dispense_date
                    , department_code = record.department_code
                    , medicine_id     = med.id
                    , delta_qty       = item_in.quantity
                    , username        = username
                )

        session.commit()
        logger.info(
            "DispensingService.update_dispensing: updated"
            , f"dispensing_id: {dispensing_id}"
            , f"username: {username}"
        )
        return cls.get_dispensing(session, record.id)


    @classmethod
    def delete_dispensing(cls, session: Session, dispensing_id: UUID, username: str) -> None:
        record = (
            session.query(PATIENT_DISPENSING_MODEL)
            .options(joinedload(PATIENT_DISPENSING_MODEL.items))
            .filter(
                PATIENT_DISPENSING_MODEL.id == dispensing_id
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not record:
            logger.warn(
                "DispensingService.delete_dispensing: not found"
                , f"dispensing_id: {dispensing_id}"
                , f"username: {username}"
            )
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "Dispensing record not found."
            )

        now_utc = utc_now_naive()
        for item in record.items:
            if item.deleted_datetime is None:
                cls._sync_stock_usage(
                    session           = session
                    , stock_date      = record.dispense_date
                    , department_code = record.department_code
                    , medicine_id     = item.medicine_id
                    , delta_qty       = -(item.quantity or Decimal("0"))
                    , username        = username
                )
                item.status_code      = STATUS_CODE_ENUM.DELETED.value
                item.deleted_by       = username
                item.deleted_datetime = now_utc

        record.status_code      = STATUS_CODE_ENUM.DELETED.value
        record.deleted_by       = username
        record.deleted_datetime = now_utc
        session.commit()
        logger.info(
            "DispensingService.delete_dispensing: soft-deleted"
            , f"dispensing_id: {dispensing_id}"
            , f"username: {username}"
        )


    @staticmethod
    def list_shifts(session: Session) -> List[SHIFT_MODEL]:
        return (
            session.query(SHIFT_MODEL)
            .filter(
                SHIFT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , SHIFT_MODEL.deleted_datetime.is_(None)
            )
            .order_by(SHIFT_MODEL.record_order, SHIFT_MODEL.code)
            .all()
        )

    @staticmethod
    def list_payment_methods(session: Session) -> List[PAYMENT_METHOD_MODEL]:
        return (
            session.query(PAYMENT_METHOD_MODEL)
            .filter(
                PAYMENT_METHOD_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PAYMENT_METHOD_MODEL.deleted_datetime.is_(None)
            )
            .order_by(PAYMENT_METHOD_MODEL.record_order, PAYMENT_METHOD_MODEL.code)
            .all()
        )

    @staticmethod
    def list_doctors(session: Session) -> List[DOCTOR_MODEL]:
        return (
            session.query(DOCTOR_MODEL)
            .filter(
                DOCTOR_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , DOCTOR_MODEL.deleted_datetime.is_(None)
            )
            .order_by(DOCTOR_MODEL.record_order, DOCTOR_MODEL.code)
            .all()
        )
