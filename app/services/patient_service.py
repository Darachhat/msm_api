from datetime import date, datetime, time, timedelta, timezone
from decimal  import Decimal
from typing   import Dict, List, Optional, Tuple
from uuid     import UUID

from fastapi        import HTTPException, status
from sqlalchemy     import func, or_
from sqlalchemy.orm import Session, joinedload

from app.core.constants         import (
    phnom_penh_cutoff_utc_bounds
    , phnom_penh_day_utc_bounds
    , utc_now_naive
)
from app.core.enum              import REPORT_PERIOD_ENUM, STATUS_CODE_ENUM
from app.core.log               import logger
from app.models.base_data_model import DISCHARGE_TYPE_MODEL, REPORT_TYPE_MODEL
from app.models.data_model      import (
    PATIENT_ADMISSION_MODEL
    , PATIENT_DISPENSING_ITEM_MODEL
    , PATIENT_DISPENSING_MODEL
    , PATIENT_MODEL
)
from app.services.notification_service import NotificationService
from app.schemas.patient_schema import (
    DischargeTypeResponse
    , PatientAdmissionResponse
    , PatientCreate
    , PatientMedicineUsageItem
    , PatientReadmit
    , PatientResponse
    , PatientUpdate
    , PatientUsageReportResponse
)


def _to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo = None)
    return dt


def _matches_tabs(med, tab_set: Optional[set]) -> bool:
    if not tab_set:
        return True
    if med.is_narcotic:
        return "NARCOTIC" in tab_set
    if med.category_code == "TABLET":
        return "TABLET" in tab_set or "PILL" in tab_set
    return "INJECTION" in tab_set


class PatientService:

    @staticmethod
    def list_discharge_types(session: Session) -> List[DISCHARGE_TYPE_MODEL]:
        rows = (
            session.query(DISCHARGE_TYPE_MODEL)
            .filter(
                DISCHARGE_TYPE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , DISCHARGE_TYPE_MODEL.deleted_datetime.is_(None)
            )
            .order_by(DISCHARGE_TYPE_MODEL.record_order, DISCHARGE_TYPE_MODEL.code)
            .all()
        )
        if not rows:
            defaults = [
                ("DEATH", "Death", "ស្លាប់", 1),
                ("TRANSFER", "Transferred / Referred", "បញ្ជូន", 2),
                ("REQUESTED", "Requested discharge", "សុំចេញ", 3),
            ]
            for code, name, name_kh, order in defaults:
                existing = session.query(DISCHARGE_TYPE_MODEL).filter(DISCHARGE_TYPE_MODEL.code == code).first()
                if not existing:
                    session.add(
                        DISCHARGE_TYPE_MODEL(
                            code           = code
                            , name         = name
                            , name_kh      = name_kh
                            , record_order = order
                            , status_code  = STATUS_CODE_ENUM.ACTIVE.value
                            , created_by   = "SYSTEM"
                        )
                    )
            session.commit()
            rows = (
                session.query(DISCHARGE_TYPE_MODEL)
                .filter(
                    DISCHARGE_TYPE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    , DISCHARGE_TYPE_MODEL.deleted_datetime.is_(None)
                )
                .order_by(DISCHARGE_TYPE_MODEL.record_order, DISCHARGE_TYPE_MODEL.code)
                .all()
            )
        return rows


    @staticmethod
    def _require_discharge_type(session: Session, code: str) -> DISCHARGE_TYPE_MODEL:
        row = (
            session.query(DISCHARGE_TYPE_MODEL)
            .filter(
                DISCHARGE_TYPE_MODEL.code == code
                , DISCHARGE_TYPE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , DISCHARGE_TYPE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Discharge type not found or inactive."
            )
        return row


    @classmethod
    def _discharge_type_map(cls, session: Session) -> Dict[str, DISCHARGE_TYPE_MODEL]:
        return {d.code: d for d in cls.list_discharge_types(session)}


    @staticmethod
    def _admission_counts(session: Session, patient_ids: List[UUID]) -> Dict[UUID, int]:
        if not patient_ids:
            return {}
        rows = (
            session.query(PATIENT_ADMISSION_MODEL.patient_id, func.count(PATIENT_ADMISSION_MODEL.id))
            .filter(
                PATIENT_ADMISSION_MODEL.patient_id.in_(patient_ids)
                , PATIENT_ADMISSION_MODEL.deleted_datetime.is_(None)
            )
            .group_by(PATIENT_ADMISSION_MODEL.patient_id)
            .all()
        )
        return {pid: cnt for pid, cnt in rows}

    @staticmethod
    def to_response(
        patient           : PATIENT_MODEL
        , dt_map          : Optional[Dict[str, DISCHARGE_TYPE_MODEL]] = None
        , admission_count : int                                       = 1
    ) -> PatientResponse:
        dt = dt_map.get(patient.discharge_type_code) if (dt_map and patient.discharge_type_code) else None
        return PatientResponse(
            id                       = patient.id
            , patient_code           = patient.patient_code
            , bed_no                 = patient.bed_no
            , full_name              = patient.full_name
            , sex                    = patient.sex
            , age                    = patient.age
            , diagnostic             = patient.diagnostic
            , pob_province           = patient.pob_province
            , date_in                = patient.date_in
            , date_out               = patient.date_out
            , discharge_type_code    = patient.discharge_type_code
            , discharge_type_name    = dt.name if dt else None
            , discharge_type_name_kh = dt.name_kh if dt else None
            , admission_status       = "DISCHARGED" if patient.date_out is not None else "ADMITTED"
            , admission_count        = max(1, admission_count)
            , note                   = patient.note
            , status_code            = patient.status_code
            , created_datetime       = patient.created_datetime
            , updated_datetime       = patient.updated_datetime
        )


    @staticmethod
    def resolve_period_range(start_date: date, period: str, end_date: Optional[date] = None) -> tuple[date, date]:
        if end_date:
            return start_date, end_date
        if period == REPORT_PERIOD_ENUM.WEEKLY.value:
            return start_date, start_date + timedelta(days = 6)
        if period == REPORT_PERIOD_ENUM.MONTHLY.value:
            next_month = (start_date.replace(day = 28) + timedelta(days = 4)).replace(day = 1)
            return start_date, next_month - timedelta(days = 1)
        return start_date, start_date


    @classmethod
    def create_patient(cls, session: Session, payload: PatientCreate, username: str) -> PatientResponse:
        date_in  = _to_naive_utc(payload.date_in) or utc_now_naive()
        date_out = _to_naive_utc(payload.date_out)
        dt_code  = (payload.discharge_type_code or "").strip() or None
        if dt_code:
            cls._require_discharge_type(session, dt_code)
            if date_out is None:
                date_out = utc_now_naive()
        if date_out and date_in and date_out < date_in:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Date out cannot be before date in."
            )
        patient = PATIENT_MODEL(
            patient_code          = payload.patient_code
            , bed_no              = payload.bed_no
            , full_name           = payload.full_name
            , sex                 = payload.sex
            , age                 = payload.age
            , diagnostic          = payload.diagnostic
            , pob_province        = payload.pob_province
            , date_in             = date_in
            , date_out            = date_out
            , discharge_type_code = dt_code
            , note                = payload.note
            , created_by          = username
        )
        session.add(patient)
        session.flush()
        session.add(
            PATIENT_ADMISSION_MODEL(
                patient_id            = patient.id
                , admission_no        = 1
                , bed_no              = patient.bed_no
                , diagnostic          = patient.diagnostic
                , age                 = patient.age
                , date_in             = patient.date_in
                , date_out            = patient.date_out
                , discharge_type_code = patient.discharge_type_code
                , note                = patient.note
                , created_by          = username
            )
        )
        NotificationService.log(
            session
            , action         = "ADD"
            , entity_type    = "PATIENT"
            , entity_id      = patient.id
            , title          = f"Admitted patient: {patient.full_name}"
            , title_kh       = f"បានបញ្ចូលអ្នកជំងឺថ្មី៖ {patient.full_name}"
            , actor_username = username
        )
        session.commit()
        session.refresh(patient)
        logger.info(
            "PatientService.create_patient: created"
            , f"patient_id: {patient.id}"
            , f"username: {username}"
        )
        counts = cls._admission_counts(session, [patient.id])
        return cls.to_response(patient, cls._discharge_type_map(session), counts.get(patient.id, 1))


    @classmethod
    def get_patient_detail(cls, session: Session, patient_id: UUID) -> PatientResponse:
        patient = cls.get_patient(session, patient_id)
        counts  = cls._admission_counts(session, [patient.id])
        return cls.to_response(patient, cls._discharge_type_map(session), counts.get(patient.id, 1))


    @classmethod
    def list_admissions(cls, session: Session, patient_id: UUID) -> List[PatientAdmissionResponse]:
        cls.get_patient(session, patient_id)
        rows = (
            session.query(PATIENT_ADMISSION_MODEL)
            .filter(
                PATIENT_ADMISSION_MODEL.patient_id == patient_id
                , PATIENT_ADMISSION_MODEL.deleted_datetime.is_(None)
            )
            .order_by(PATIENT_ADMISSION_MODEL.admission_no.desc(), PATIENT_ADMISSION_MODEL.date_in.desc())
            .all()
        )
        dt_map = cls._discharge_type_map(session)
        result = []
        for a in rows:
            dt = dt_map.get(a.discharge_type_code) if a.discharge_type_code else None
            result.append(
                PatientAdmissionResponse(
                    id                       = a.id
                    , patient_id             = a.patient_id
                    , admission_no           = a.admission_no
                    , bed_no                 = a.bed_no
                    , diagnostic             = a.diagnostic
                    , age                    = a.age
                    , date_in                = a.date_in
                    , date_out               = a.date_out
                    , discharge_type_code    = a.discharge_type_code
                    , discharge_type_name    = dt.name if dt else None
                    , discharge_type_name_kh = dt.name_kh if dt else None
                    , admission_status       = "DISCHARGED" if a.date_out is not None else "ADMITTED"
                    , note                   = a.note
                    , created_datetime       = a.created_datetime
                )
            )
        return result


    @classmethod
    def readmit_patient(
        cls
        , session    : Session
        , patient_id : UUID
        , payload    : PatientReadmit
        , username   : str
    ) -> PatientResponse:
        patient = cls.get_patient(session, patient_id)
        if patient.date_out is None:
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "Patient is currently admitted. Discharge the patient before re-admitting."
            )

        max_no = (
            session.query(func.max(PATIENT_ADMISSION_MODEL.admission_no))
            .filter(
                PATIENT_ADMISSION_MODEL.patient_id == patient.id
                , PATIENT_ADMISSION_MODEL.deleted_datetime.is_(None)
            )
            .scalar()
        ) or 0
        next_no = int(max_no) + 1
        date_in = _to_naive_utc(payload.date_in) or utc_now_naive()
        now_utc = utc_now_naive()

        adm = PATIENT_ADMISSION_MODEL(
            patient_id     = patient.id
            , admission_no = next_no
            , bed_no       = payload.bed_no if payload.bed_no is not None else patient.bed_no
            , diagnostic   = payload.diagnostic if payload.diagnostic is not None else patient.diagnostic
            , age          = payload.age if payload.age is not None else patient.age
            , date_in      = date_in
            , note         = payload.note
            , created_by   = username
        )
        session.add(adm)

        patient.date_in             = date_in
        patient.date_out            = None
        patient.discharge_type_code = None
        if payload.bed_no is not None:
            patient.bed_no = payload.bed_no
        if payload.diagnostic is not None:
            patient.diagnostic = payload.diagnostic
        if payload.age is not None:
            patient.age = payload.age
        if payload.note is not None:
            patient.note = payload.note
        patient.updated_by       = username
        patient.updated_datetime = now_utc

        NotificationService.log(
            session
            , action         = "ADD"
            , entity_type    = "PATIENT"
            , entity_id      = patient.id
            , title          = f"Re-admitted patient (#{next_no}): {patient.full_name}"
            , title_kh       = f"អ្នកជំងឺចូលសម្រាកម្តងទៀត (លើកទី {next_no})៖ {patient.full_name}"
            , actor_username = username
        )
        session.commit()
        session.refresh(patient)
        logger.info(
            "PatientService.readmit_patient: re-admitted"
            , f"patient_id: {patient_id}"
            , f"admission_no: {next_no}"
            , f"username: {username}"
        )
        return cls.to_response(patient, cls._discharge_type_map(session), next_no)


    @classmethod
    def list_patients(
        cls
        , session          : Session
        , name             : Optional[str]  = None
        , search           : Optional[str]  = None
        , admission_status : Optional[str]  = None
        , sex              : Optional[str]  = None
        , discharge_type   : Optional[str]  = None
        , date_in          : Optional[date] = None
        , start_date       : Optional[date] = None
        , end_date         : Optional[date] = None
        , limit            : int            = 100
        , offset           : int            = 0
    ) -> Tuple[List[PatientResponse], int]:
        query = session.query(PATIENT_MODEL).filter(
            PATIENT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
            , PATIENT_MODEL.deleted_datetime.is_(None)
        )
        term = (search or name or "").strip()
        if term:
            pattern = f"%{term}%"
            query   = query.filter(
                or_(
                    PATIENT_MODEL.full_name.ilike(pattern)
                    , PATIENT_MODEL.patient_code.ilike(pattern)
                    , PATIENT_MODEL.bed_no.ilike(pattern)
                    , PATIENT_MODEL.diagnostic.ilike(pattern)
                )
            )
        st = (admission_status or "").strip().upper()
        dt_filter = (discharge_type or "").strip().upper()
        if st == "ADMITTED":
            query = query.filter(PATIENT_MODEL.date_out.is_(None))
        elif st == "DISCHARGED":
            query = query.filter(PATIENT_MODEL.date_out.is_not(None))
        if sex:
            query = query.filter(PATIENT_MODEL.sex == sex.strip().upper())
        if dt_filter:
            query = query.filter(PATIENT_MODEL.discharge_type_code == dt_filter)
        if date_in:
            s_utc, e_utc = phnom_penh_day_utc_bounds(date_in)
            if st == "DISCHARGED" or dt_filter:
                query = query.filter(
                    PATIENT_MODEL.date_out.is_not(None)
                    , PATIENT_MODEL.date_out >= s_utc
                    , PATIENT_MODEL.date_out <= e_utc
                )
            else:
                query = query.filter(
                    PATIENT_MODEL.date_in <= e_utc
                    , or_(PATIENT_MODEL.date_out.is_(None), PATIENT_MODEL.date_out >= s_utc)
                )
        if start_date:
            s_utc, _ = phnom_penh_day_utc_bounds(start_date)
            query = query.filter(PATIENT_MODEL.date_in >= s_utc)
        if end_date:
            _, e_utc = phnom_penh_day_utc_bounds(end_date)
            query = query.filter(PATIENT_MODEL.date_in <= e_utc)

        total = query.count()
        trimmed_bed = func.nullif(func.trim(PATIENT_MODEL.bed_no), "")
        rows  = (
            query.order_by(
                trimmed_bed.is_(None).asc()
                , func.length(trimmed_bed).asc()
                , trimmed_bed.asc()
                , PATIENT_MODEL.date_in.desc()
                , PATIENT_MODEL.created_datetime.desc()
                , PATIENT_MODEL.full_name.asc()
            )
            .offset(offset)
            .limit(limit)
            .all()
        )
        dt_map = cls._discharge_type_map(session)
        counts = cls._admission_counts(session, [r.id for r in rows])
        return [cls.to_response(r, dt_map, counts.get(r.id, 1)) for r in rows], total


    @staticmethod
    def get_patient(session: Session, patient_id: UUID) -> PATIENT_MODEL:
        patient = (
            session.query(PATIENT_MODEL)
            .filter(
                PATIENT_MODEL.id == patient_id
                , PATIENT_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not patient:
            logger.warn(
                "PatientService.get_patient: not found"
                , f"patient_id: {patient_id}"
            )
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "Patient not found."
            )
        return patient


    @classmethod
    def update_patient(
        cls
        , session    : Session
        , patient_id : UUID
        , payload    : PatientUpdate
        , username   : str
    ) -> PatientResponse:
        patient  = cls.get_patient(session, patient_id)
        updates  = payload.model_dump(exclude_unset = True)
        if "date_in" in updates and updates["date_in"] is not None:
            updates["date_in"] = _to_naive_utc(updates["date_in"])
        if "date_out" in updates:
            updates["date_out"] = _to_naive_utc(updates["date_out"])
        if "discharge_type_code" in updates:
            dt_code = (updates["discharge_type_code"] or "").strip() or None
            updates["discharge_type_code"] = dt_code
            if dt_code:
                cls._require_discharge_type(session, dt_code)
                if updates.get("date_out") is None and patient.date_out is None:
                    updates["date_out"] = utc_now_naive()
            else:
                if patient.date_out is not None:
                    raise HTTPException(
                        status_code = status.HTTP_400_BAD_REQUEST
                        , detail    = "Patient is already discharged. Use Re-admit to start a new admission."
                    )
                if "date_out" not in updates:
                    updates["date_out"] = None
        if patient.date_out is not None and "date_out" in updates and updates["date_out"] is None:
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "Patient is already discharged. Use Re-admit to start a new admission."
            )
        new_in   = updates.get("date_in", patient.date_in)
        new_out  = updates.get("date_out", patient.date_out)
        if new_out and new_in and new_out < new_in:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Date out cannot be before date in."
            )
        for k, v in updates.items():
            setattr(patient, k, v)
        patient.updated_by       = username
        patient.updated_datetime = utc_now_naive()

        latest_adm = (
            session.query(PATIENT_ADMISSION_MODEL)
            .filter(
                PATIENT_ADMISSION_MODEL.patient_id == patient.id
                , PATIENT_ADMISSION_MODEL.deleted_datetime.is_(None)
            )
            .order_by(PATIENT_ADMISSION_MODEL.admission_no.desc())
            .first()
        )
        if latest_adm:
            for field in ("bed_no", "diagnostic", "age", "date_in", "date_out", "discharge_type_code", "note"):
                if field in updates:
                    setattr(latest_adm, field, updates[field])
            latest_adm.updated_by       = username
            latest_adm.updated_datetime = patient.updated_datetime
        disp_sync = {}
        if "full_name" in updates:
            disp_sync[PATIENT_DISPENSING_MODEL.patient_name] = patient.full_name
        if "sex" in updates:
            disp_sync[PATIENT_DISPENSING_MODEL.sex] = patient.sex
        if "age" in updates:
            disp_sync[PATIENT_DISPENSING_MODEL.age] = patient.age
        if "diagnostic" in updates:
            disp_sync[PATIENT_DISPENSING_MODEL.diagnostic] = patient.diagnostic
        if "pob_province" in updates:
            disp_sync[PATIENT_DISPENSING_MODEL.address_province] = patient.pob_province
        if disp_sync:
            disp_sync[PATIENT_DISPENSING_MODEL.updated_by] = username
            disp_sync[PATIENT_DISPENSING_MODEL.updated_datetime] = patient.updated_datetime
            (
                session.query(PATIENT_DISPENSING_MODEL)
                .filter(
                    PATIENT_DISPENSING_MODEL.patient_id == patient.id
                    , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                )
                .update(disp_sync, synchronize_session=False)
            )
        NotificationService.log(
            session
            , action         = "UPDATE"
            , entity_type    = "PATIENT"
            , entity_id      = patient.id
            , title          = f"Updated patient: {patient.full_name}"
            , title_kh       = f"បានកែប្រែព័ត៌មានអ្នកជំងឺ៖ {patient.full_name}"
            , message        = f"Discharge: {patient.discharge_type_code}" if patient.discharge_type_code else None
            , message_kh     = f"ប្រភេទចេញ៖ {patient.discharge_type_code}" if patient.discharge_type_code else None
            , actor_username = username
        )
        session.commit()
        session.refresh(patient)
        logger.info(
            "PatientService.update_patient: updated"
            , f"patient_id: {patient_id}"
            , f"username: {username}"
        )
        counts = cls._admission_counts(session, [patient.id])
        return cls.to_response(patient, cls._discharge_type_map(session), counts.get(patient.id, 1))


    @classmethod
    def get_patient_detail(cls, session: Session, patient_id: UUID) -> PatientResponse:
        patient = cls.get_patient(session, patient_id)
        counts  = cls._admission_counts(session, [patient.id])
        return cls.to_response(patient, cls._discharge_type_map(session), counts.get(patient.id, 1))


    @classmethod
    def list_admissions(cls, session: Session, patient_id: UUID) -> List[PatientAdmissionResponse]:
        cls.get_patient(session, patient_id)
        rows = (
            session.query(PATIENT_ADMISSION_MODEL)
            .filter(
                PATIENT_ADMISSION_MODEL.patient_id == patient_id
                , PATIENT_ADMISSION_MODEL.deleted_datetime.is_(None)
            )
            .order_by(PATIENT_ADMISSION_MODEL.admission_no.desc(), PATIENT_ADMISSION_MODEL.date_in.desc())
            .all()
        )
        dt_map = cls._discharge_type_map(session)
        result = []
        for a in rows:
            dt = dt_map.get(a.discharge_type_code) if a.discharge_type_code else None
            result.append(
                PatientAdmissionResponse(
                    id                       = a.id
                    , patient_id             = a.patient_id
                    , admission_no           = a.admission_no
                    , bed_no                 = a.bed_no
                    , diagnostic             = a.diagnostic
                    , age                    = a.age
                    , date_in                = a.date_in
                    , date_out               = a.date_out
                    , discharge_type_code    = a.discharge_type_code
                    , discharge_type_name    = dt.name if dt else None
                    , discharge_type_name_kh = dt.name_kh if dt else None
                    , admission_status       = "DISCHARGED" if a.date_out is not None else "ADMITTED"
                    , note                   = a.note
                    , created_datetime       = a.created_datetime
                )
            )
        return result


    @classmethod
    def readmit_patient(
        cls
        , session    : Session
        , patient_id : UUID
        , payload    : PatientReadmit
        , username   : str
    ) -> PatientResponse:
        patient = cls.get_patient(session, patient_id)
        if patient.date_out is None:
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "Patient is currently admitted. Discharge the patient before re-admitting."
            )

        max_no = (
            session.query(func.max(PATIENT_ADMISSION_MODEL.admission_no))
            .filter(
                PATIENT_ADMISSION_MODEL.patient_id == patient.id
                , PATIENT_ADMISSION_MODEL.deleted_datetime.is_(None)
            )
            .scalar()
        ) or 0
        next_no = int(max_no) + 1
        date_in = _to_naive_utc(payload.date_in) or utc_now_naive()
        now_utc = utc_now_naive()

        adm = PATIENT_ADMISSION_MODEL(
            patient_id     = patient.id
            , admission_no = next_no
            , bed_no       = payload.bed_no if payload.bed_no is not None else patient.bed_no
            , diagnostic   = payload.diagnostic if payload.diagnostic is not None else patient.diagnostic
            , age          = payload.age if payload.age is not None else patient.age
            , date_in      = date_in
            , note         = payload.note
            , created_by   = username
        )
        session.add(adm)

        patient.date_in             = date_in
        patient.date_out            = None
        patient.discharge_type_code = None
        if payload.bed_no is not None:
            patient.bed_no = payload.bed_no
        if payload.diagnostic is not None:
            patient.diagnostic = payload.diagnostic
        if payload.age is not None:
            patient.age = payload.age
        if payload.note is not None:
            patient.note = payload.note
        patient.updated_by       = username
        patient.updated_datetime = now_utc

        NotificationService.log(
            session
            , action         = "ADD"
            , entity_type    = "PATIENT"
            , entity_id      = patient.id
            , title          = f"Re-admitted patient (#{next_no}): {patient.full_name}"
            , title_kh       = f"អ្នកជំងឺចូលសម្រាកម្តងទៀត (លើកទី {next_no})៖ {patient.full_name}"
            , actor_username = username
        )
        session.commit()
        session.refresh(patient)
        logger.info(
            "PatientService.readmit_patient: re-admitted"
            , f"patient_id: {patient_id}"
            , f"admission_no: {next_no}"
            , f"username: {username}"
        )
        return cls.to_response(patient, cls._discharge_type_map(session), next_no)


    @classmethod
    def delete_patient(cls, session: Session, patient_id: UUID, username: str) -> None:
        patient = cls.get_patient(session, patient_id)
        has_usage = (
            session.query(PATIENT_DISPENSING_MODEL.id)
            .filter(
                PATIENT_DISPENSING_MODEL.patient_id == patient.id
                , PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.items.any(
                    (PATIENT_DISPENSING_ITEM_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
                    & PATIENT_DISPENSING_ITEM_MODEL.deleted_datetime.is_(None)
                )
            )
            .first()
        )
        if has_usage:
            raise HTTPException(
                status_code = status.HTTP_409_CONFLICT
                , detail    = "Cannot delete patient because they have recorded medicine usage. Please delete their usage records first."
            )
        patient.status_code      = STATUS_CODE_ENUM.DELETED.value
        patient.deleted_by       = username
        patient.deleted_datetime = utc_now_naive()
        NotificationService.log(
            session
            , action         = "DELETE"
            , entity_type    = "PATIENT"
            , entity_id      = patient.id
            , title          = f"Deleted patient: {patient.full_name}"
            , title_kh       = f"បានលុបអ្នកជំងឺ៖ {patient.full_name}"
            , actor_username = username
        )
        session.commit()
        logger.info(
            "PatientService.delete_patient: soft-deleted"
            , f"patient_id: {patient_id}"
            , f"username: {username}"
        )


    @classmethod
    def get_patient_usage_report(
        cls
        , session      : Session
        , start_date   : date
        , period       : str           = "DAILY"
        , end_date     : Optional[date] = None
        , tabs         : Optional[str]  = None
        , patient_id   : Optional[UUID] = None
        , patient_name : Optional[str]  = None
    ) -> List[PatientUsageReportResponse]:
        s_date, e_date = cls.resolve_period_range(start_date, period, end_date)
        tab_set = {t.strip().upper() for t in tabs.split(",") if t.strip()} if tabs else None

        rt = (
            session.query(REPORT_TYPE_MODEL.day_start_time)
            .filter(
                REPORT_TYPE_MODEL.code == "PATIENT_USAGE"
                , REPORT_TYPE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , REPORT_TYPE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        day_start = rt[0] if rt and rt[0] else "00:00"
        start_utc, end_utc_excl = phnom_penh_cutoff_utc_bounds(s_date, e_date, day_start)
        query = (
            session.query(PATIENT_DISPENSING_MODEL)
            .options(joinedload(PATIENT_DISPENSING_MODEL.items).joinedload(PATIENT_DISPENSING_ITEM_MODEL.medicine))
            .filter(
                PATIENT_DISPENSING_MODEL.dispense_date >= start_utc
                , PATIENT_DISPENSING_MODEL.dispense_date < end_utc_excl
                , PATIENT_DISPENSING_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
            )
        )
        if patient_id:
            query = query.filter(PATIENT_DISPENSING_MODEL.patient_id == patient_id)
        if patient_name:
            query = query.filter(PATIENT_DISPENSING_MODEL.patient_name.ilike(f"%{patient_name}%"))

        dispensings = query.all()
        grouped: Dict[str, dict] = {}

        patient_ids = {d.patient_id for d in dispensings if d.patient_id}
        patients_by_id: Dict[UUID, PATIENT_MODEL] = {}
        if patient_ids:
            patient_rows = (
                session.query(PATIENT_MODEL)
                .filter(
                    PATIENT_MODEL.id.in_(patient_ids)
                    , PATIENT_MODEL.deleted_datetime.is_(None)
                )
                .all()
            )
            patients_by_id = {p.id: p for p in patient_rows}

        for d in dispensings:
            key = str(d.patient_id) if d.patient_id else d.patient_name.strip().lower()
            for it in d.items:
                if it.deleted_datetime is not None or not it.medicine:
                    continue
                m = it.medicine
                if not _matches_tabs(m, tab_set):
                    continue
                if key not in grouped:
                    p_rec = patients_by_id.get(d.patient_id) if d.patient_id else None
                    grouped[key] = {
                        "patient_id"     : d.patient_id
                        , "patient_code" : p_rec.patient_code if p_rec else None
                        , "patient_name" : p_rec.full_name if p_rec else d.patient_name
                        , "sex"          : p_rec.sex if p_rec else d.sex
                        , "age"          : p_rec.age if p_rec else d.age
                        , "diagnostic"   : p_rec.diagnostic if p_rec else d.diagnostic
                        , "pob_province" : p_rec.pob_province if p_rec else d.address_province
                        , "date_in"      : p_rec.date_in if p_rec else None
                        , "meds"         : {}
                    }
                meds_map = grouped[key]["meds"]
                if m.id not in meds_map:
                    meds_map[m.id] = {
                        "item"   : PatientMedicineUsageItem(
                            medicine_id      = m.id
                            , medicine_code  = m.code
                            , medicine_name  = m.name
                            , category_code  = m.category_code
                            , is_narcotic    = m.is_narcotic
                            , form_code      = m.form_code
                            , dosage         = m.dosage
                            , sort_order     = m.sort_order or 0
                            , total_quantity = Decimal("0")
                            , days_count     = 0
                        )
                        , "days" : set()
                    }
                meds_map[m.id]["item"].total_quantity += it.quantity or Decimal("0")
                meds_map[m.id]["days"].add(d.dispense_date)

        output: List[PatientUsageReportResponse] = []
        for v in grouped.values():
            meds_list: List[PatientMedicineUsageItem] = []
            for entry in v["meds"].values():
                entry["item"].days_count = len(entry["days"])
                meds_list.append(entry["item"])
            meds_list.sort(key = lambda x: (x.sort_order, x.medicine_name))
            output.append(
                PatientUsageReportResponse(
                    patient_id       = v["patient_id"]
                    , patient_code   = v["patient_code"]
                    , patient_name   = v["patient_name"]
                    , sex            = v["sex"]
                    , age            = v["age"]
                    , diagnostic     = v["diagnostic"]
                    , pob_province   = v["pob_province"]
                    , date_in        = v["date_in"]
                    , start_date     = s_date
                    , end_date       = e_date
                    , medicines      = meds_list
                )
            )
        return output
