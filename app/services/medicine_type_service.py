from typing import List

from fastapi        import HTTPException, status
from sqlalchemy     import func
from sqlalchemy.orm import Session

from app.core.constants         import utc_now_naive
from app.core.enum              import STATUS_CODE_ENUM
from app.core.log               import logger
from app.models.base_data_model import (
    MEDICINE_CATEGORY_MODEL
    , MEDICINE_FORM_MODEL
    , MEDICINE_MODEL
)
from app.schemas.medicine_schema import (
    MedicineCategoryCreate
    , MedicineCategoryResponse
    , MedicineCategoryUpdate
    , MedicineFormCreate
    , MedicineFormResponse
    , MedicineFormUpdate
)

_VALID_STATUS = (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value)


def _http(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code = code, detail = detail)


class MedicineTypeService:
    """CRUD for the medicine types: base_data.medicine_category and base_data.medicine_form."""

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _medicine_counts(session: Session, column) -> dict:
        rows = (
            session.query(column, func.count(MEDICINE_MODEL.id))
            .filter(
                MEDICINE_MODEL.deleted_datetime.is_(None)
                , MEDICINE_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .group_by(column)
            .all()
        )
        return {code: count for code, count in rows}

    @staticmethod
    def _active_medicine_count(session: Session, column, code: str) -> int:
        return (
            session.query(func.count(MEDICINE_MODEL.id))
            .filter(
                column == code
                , MEDICINE_MODEL.deleted_datetime.is_(None)
                , MEDICINE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
            )
            .scalar()
        ) or 0

    @staticmethod
    def _total_medicine_count(session: Session, column, code: str) -> int:
        return (
            session.query(func.count(MEDICINE_MODEL.id))
            .filter(
                column == code
                , MEDICINE_MODEL.deleted_datetime.is_(None)
                , MEDICINE_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .scalar()
        ) or 0

    @staticmethod
    def _check_status(value: str) -> None:
        if value not in _VALID_STATUS:
            raise _http(status.HTTP_422_UNPROCESSABLE_ENTITY, "status_code must be ACTIVE or INACTIVE.")

    @staticmethod
    def _check_form_exists(session: Session, form_code: str) -> None:
        form = (
            session.query(MEDICINE_FORM_MODEL)
            .filter(
                MEDICINE_FORM_MODEL.code == form_code
                , MEDICINE_FORM_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
            )
            .first()
        )
        if not form:
            raise _http(status.HTTP_422_UNPROCESSABLE_ENTITY, "Default form not found.")

    # ------------------------------------------------------------------ categories

    @staticmethod
    def _category_response(c: MEDICINE_CATEGORY_MODEL, count: int) -> MedicineCategoryResponse:
        res = MedicineCategoryResponse.model_validate(c)
        res.medicine_count = count
        return res

    @classmethod
    def list_categories(cls, session: Session, include_inactive: bool = False) -> List[MedicineCategoryResponse]:
        query = session.query(MEDICINE_CATEGORY_MODEL).filter(
            MEDICINE_CATEGORY_MODEL.deleted_datetime.is_(None)
            , MEDICINE_CATEGORY_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
        )
        if not include_inactive:
            query = query.filter(MEDICINE_CATEGORY_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
        rows   = query.order_by(MEDICINE_CATEGORY_MODEL.record_order, MEDICINE_CATEGORY_MODEL.code).all()
        counts = cls._medicine_counts(session, MEDICINE_MODEL.category_code)
        return [cls._category_response(c, counts.get(c.code, 0)) for c in rows]

    @staticmethod
    def _get_category(session: Session, category_id) -> MEDICINE_CATEGORY_MODEL:
        row = (
            session.query(MEDICINE_CATEGORY_MODEL)
            .filter(
                MEDICINE_CATEGORY_MODEL.id == category_id
                , MEDICINE_CATEGORY_MODEL.deleted_datetime.is_(None)
                , MEDICINE_CATEGORY_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .first()
        )
        if not row:
            raise _http(status.HTTP_404_NOT_FOUND, "Medicine type not found.")
        return row

    @classmethod
    def create_category(cls, session: Session, payload: MedicineCategoryCreate, username: str) -> MedicineCategoryResponse:
        if session.query(MEDICINE_CATEGORY_MODEL.id).filter(MEDICINE_CATEGORY_MODEL.code == payload.code).first():
            raise _http(status.HTTP_409_CONFLICT, "Medicine type code already exists.")
        if payload.default_form_code:
            cls._check_form_exists(session, payload.default_form_code)
        row = MEDICINE_CATEGORY_MODEL(
            **payload.model_dump()
            , is_system  = False
            , created_by = username
        )
        # a narcotic type always asks for the doctor
        if row.is_narcotic:
            row.requires_doctor = True
        session.add(row)
        session.commit()
        session.refresh(row)
        logger.info("MedicineTypeService.create_category: created", f"code: {row.code}", f"username: {username}")
        return cls._category_response(row, 0)

    @classmethod
    def update_category(cls, session: Session, category_id, payload: MedicineCategoryUpdate, username: str) -> MedicineCategoryResponse:
        row  = cls._get_category(session, category_id)
        data = payload.model_dump(exclude_unset = True)

        if "status_code" in data:
            if data["status_code"] is None:
                data.pop("status_code")
            else:
                cls._check_status(data["status_code"])
                if data["status_code"] == STATUS_CODE_ENUM.INACTIVE.value:
                    if row.is_system:
                        raise _http(status.HTTP_400_BAD_REQUEST, "A system medicine type cannot be deactivated.")
                    if cls._active_medicine_count(session, MEDICINE_MODEL.category_code, row.code):
                        raise _http(status.HTTP_409_CONFLICT, "Move or deactivate the medicines of this type first.")
        if data.get("default_form_code"):
            cls._check_form_exists(session, data["default_form_code"])
        if row.is_system and data.get("is_narcotic") is False and row.is_narcotic:
            raise _http(status.HTTP_400_BAD_REQUEST, "A system medicine type cannot stop being narcotic.")

        for field, value in data.items():
            setattr(row, field, value)
        if row.is_narcotic:
            row.requires_doctor = True
        row.updated_by       = username
        row.updated_datetime = utc_now_naive()

        # keep medicine.is_narcotic in sync with the type
        if "is_narcotic" in data:
            session.query(MEDICINE_MODEL).filter(MEDICINE_MODEL.category_code == row.code).update(
                {MEDICINE_MODEL.is_narcotic: row.is_narcotic}
                , synchronize_session = False
            )
        session.commit()
        session.refresh(row)
        logger.info("MedicineTypeService.update_category: updated", f"code: {row.code}", f"username: {username}")
        return cls._category_response(row, cls._total_medicine_count(session, MEDICINE_MODEL.category_code, row.code))

    @classmethod
    def delete_category(cls, session: Session, category_id, username: str) -> dict:
        row = cls._get_category(session, category_id)
        if row.is_system:
            raise _http(status.HTTP_400_BAD_REQUEST, "A system medicine type cannot be deleted.")
        if cls._total_medicine_count(session, MEDICINE_MODEL.category_code, row.code):
            raise _http(status.HTTP_409_CONFLICT, "This type still has medicines. Move or delete them first.")
        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.deleted_by       = username
        row.deleted_datetime = utc_now_naive()
        session.commit()
        logger.info("MedicineTypeService.delete_category: deleted", f"code: {row.code}", f"username: {username}")
        return {"id": str(row.id), "deleted": True}

    # ------------------------------------------------------------------ forms

    @staticmethod
    def _form_response(f: MEDICINE_FORM_MODEL, count: int) -> MedicineFormResponse:
        res = MedicineFormResponse.model_validate(f)
        res.medicine_count = count
        return res

    @classmethod
    def list_forms(cls, session: Session, include_inactive: bool = False) -> List[MedicineFormResponse]:
        query = session.query(MEDICINE_FORM_MODEL).filter(
            MEDICINE_FORM_MODEL.deleted_datetime.is_(None)
            , MEDICINE_FORM_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
        )
        if not include_inactive:
            query = query.filter(MEDICINE_FORM_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
        rows   = query.order_by(MEDICINE_FORM_MODEL.record_order, MEDICINE_FORM_MODEL.code).all()
        counts = cls._medicine_counts(session, MEDICINE_MODEL.form_code)
        return [cls._form_response(f, counts.get(f.code, 0)) for f in rows]

    @staticmethod
    def _get_form(session: Session, form_id) -> MEDICINE_FORM_MODEL:
        row = (
            session.query(MEDICINE_FORM_MODEL)
            .filter(
                MEDICINE_FORM_MODEL.id == form_id
                , MEDICINE_FORM_MODEL.deleted_datetime.is_(None)
                , MEDICINE_FORM_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .first()
        )
        if not row:
            raise _http(status.HTTP_404_NOT_FOUND, "Medicine form not found.")
        return row

    @classmethod
    def create_form(cls, session: Session, payload: MedicineFormCreate, username: str) -> MedicineFormResponse:
        if session.query(MEDICINE_FORM_MODEL.id).filter(MEDICINE_FORM_MODEL.code == payload.code).first():
            raise _http(status.HTTP_409_CONFLICT, "Medicine form code already exists.")
        row = MEDICINE_FORM_MODEL(**payload.model_dump(), is_system = False, created_by = username)
        session.add(row)
        session.commit()
        session.refresh(row)
        logger.info("MedicineTypeService.create_form: created", f"code: {row.code}", f"username: {username}")
        return cls._form_response(row, 0)

    @classmethod
    def update_form(cls, session: Session, form_id, payload: MedicineFormUpdate, username: str) -> MedicineFormResponse:
        row  = cls._get_form(session, form_id)
        data = payload.model_dump(exclude_unset = True)
        if "status_code" in data:
            if data["status_code"] is None:
                data.pop("status_code")
            else:
                cls._check_status(data["status_code"])
                if data["status_code"] == STATUS_CODE_ENUM.INACTIVE.value:
                    if row.is_system:
                        raise _http(status.HTTP_400_BAD_REQUEST, "A system medicine form cannot be deactivated.")
                    if cls._active_medicine_count(session, MEDICINE_MODEL.form_code, row.code):
                        raise _http(status.HTTP_409_CONFLICT, "Move or deactivate the medicines using this form first.")
        for field, value in data.items():
            setattr(row, field, value)
        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        logger.info("MedicineTypeService.update_form: updated", f"code: {row.code}", f"username: {username}")
        return cls._form_response(row, cls._total_medicine_count(session, MEDICINE_MODEL.form_code, row.code))

    @classmethod
    def delete_form(cls, session: Session, form_id, username: str) -> dict:
        row = cls._get_form(session, form_id)
        if row.is_system:
            raise _http(status.HTTP_400_BAD_REQUEST, "A system medicine form cannot be deleted.")
        if cls._total_medicine_count(session, MEDICINE_MODEL.form_code, row.code):
            raise _http(status.HTTP_409_CONFLICT, "This form is still used by medicines.")
        if session.query(MEDICINE_CATEGORY_MODEL.id).filter(
            MEDICINE_CATEGORY_MODEL.default_form_code == row.code
            , MEDICINE_CATEGORY_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
        ).first():
            raise _http(status.HTTP_409_CONFLICT, "This form is the default form of a medicine type.")
        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.deleted_by       = username
        row.deleted_datetime = utc_now_naive()
        session.commit()
        logger.info("MedicineTypeService.delete_form: deleted", f"code: {row.code}", f"username: {username}")
        return {"id": str(row.id), "deleted": True}
