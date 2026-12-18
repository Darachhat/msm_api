from datetime import date, datetime, time
import re
from typing   import Dict, List, Optional, Tuple
from uuid     import UUID, uuid4

from fastapi        import HTTPException, status
from sqlalchemy     import func
from sqlalchemy.orm import Session

from app.core.config            import settings
from app.core.constants         import utc_now_naive
from app.core.enum              import STATUS_CODE_ENUM, is_admin_role
from app.core.log               import logger
from app.core.security          import decrypt_secret, encrypt_secret, hash_password, mask_secret
from app.models.base_data_model import (
    APP_SETTING_MODEL
    , DOCTOR_MODEL
    , PAYMENT_METHOD_MODEL
    , REPORT_TYPE_MODEL
    , RESPONSE_MESSAGE_MODEL
    , ROLE_MODEL
    , SHIFT_MODEL
    , STORAGE_ACCOUNT_MODEL
    , SYSTEM_ASSET_MODEL
)
from app.models.data_model      import FILE_OBJECT_MODEL, PATIENT_DISPENSING_MODEL, REFRESH_TOKEN_MODEL, USER_MODEL
from app.models.track_model     import AUTH_AUDIT_LOG_MODEL
from app.schemas.setting_schema import (
    AppSettingResponse
    , AppSettingUpdate
    , DoctorCreate
    , DoctorSettingResponse
    , DoctorUpdate
    , LoginHistoryResponse
    , PaymentMethodCreate
    , PaymentMethodSettingResponse
    , PaymentMethodUpdate
    , PublicAssetItem
    , ResponseMessageCreate
    , ResponseMessageResponse
    , ResponseMessageUpdate
    , RoleCreate
    , RolePermissionResponse
    , RoleResponse
    , RoleUpdate
    , ShiftCreate
    , ShiftSettingResponse
    , ShiftUpdate
    , StorageAccountCreate
    , StorageAccountResponse
    , StorageAccountTestResult
    , StorageAccountUpdate
    , SystemAssetResponse
    , UserCreateByAdmin
    , UserUpdateByAdmin
)
from app.services.file_service       import FileService
from app.services.permission_service       import PermissionService
from app.services.r2_object_service        import R2ObjectService
from app.services.response_message_service import ResponseMessageService


def _generate_role_code(name: str) -> str:
    slug = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")[:40]
    if len(slug) < 2:
        slug = f"ROLE_{uuid4().hex[:6].upper()}"
    return slug


class SettingService:
    """Manages Users, Roles, Permissions, and Login History for the Setting tab."""

    @staticmethod
    def list_users(
        session  : Session
        , search : Optional[str] = None
        , limit  : int           = 100
        , offset : int           = 0
    ) -> List[USER_MODEL]:
        query = session.query(USER_MODEL).filter(USER_MODEL.deleted_datetime.is_(None))
        if search:
            query = query.filter(
                (USER_MODEL.username.ilike(f"%{search}%"))
                | (USER_MODEL.full_name.ilike(f"%{search}%"))
            )
        return query.order_by(USER_MODEL.created_datetime.desc()).offset(offset).limit(limit).all()


    @staticmethod
    def create_user(session: Session, payload: UserCreateByAdmin, actor: str) -> USER_MODEL:
        existing = session.query(USER_MODEL).filter(USER_MODEL.username == payload.username).first()
        if existing:
            logger.warn(
                "SettingService.create_user: duplicate username"
                , f"username: {payload.username}"
                , f"actor: {actor}"
            )
            raise HTTPException(
                status_code = status.HTTP_409_CONFLICT
                , detail    = "Username already exists."
            )

        role = session.query(ROLE_MODEL).filter(ROLE_MODEL.code == payload.role_code).first()
        if not role:
            logger.warn(
                "SettingService.create_user: invalid role_code"
                , f"role_code: {payload.role_code}"
                , f"actor: {actor}"
            )
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "Invalid role_code."
            )

        user = USER_MODEL(
            username          = payload.username
            , email           = payload.email
            , full_name       = payload.full_name
            , full_name_kh    = payload.full_name_kh
            , password_hash   = hash_password(payload.password)
            , role_code       = payload.role_code
            , department_code = payload.department_code
            , is_active       = True
            , status_code     = STATUS_CODE_ENUM.ACTIVE.value
            , created_by      = actor
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        logger.info(
            "SettingService.create_user: created"
            , f"user_id: {user.id}"
            , f"username: {user.username}"
            , f"role_code: {user.role_code}"
            , f"actor: {actor}"
        )
        return user


    @staticmethod
    def update_user(
        session     : Session
        , user_id   : UUID
        , payload   : UserUpdateByAdmin
        , actor     : str
    ) -> USER_MODEL:
        user = (
            session.query(USER_MODEL)
            .filter(
                USER_MODEL.id == user_id
                , USER_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not user:
            logger.warn(
                "SettingService.update_user: user not found"
                , f"user_id: {user_id}"
                , f"actor: {actor}"
            )
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "User not found."
            )

        data                 = payload.model_dump(exclude_unset = True)
        must_revoke_sessions = False
        if "password" in data:
            pw = data.pop("password")
            if pw:
                user.password_hash   = hash_password(pw)
                must_revoke_sessions = True
        if data.get("is_active") is False:
            must_revoke_sessions = True
        for k, v in data.items():
            setattr(user, k, v)

        now_utc               = utc_now_naive()
        user.updated_by       = actor
        user.updated_datetime = now_utc

        if must_revoke_sessions:
            user.token_version = (user.token_version or 0) + 1
            session.query(REFRESH_TOKEN_MODEL).filter(
                REFRESH_TOKEN_MODEL.user_id == user.id
                , REFRESH_TOKEN_MODEL.revoked.is_(False)
            ).update({
                "revoked"            : True
                , "revoked_datetime" : now_utc
                , "revoke_reason"    : "ADMIN_USER_UPDATED"
                , "updated_by"       : actor
            })

        session.commit()
        session.refresh(user)
        logger.info(
            "SettingService.update_user: updated"
            , f"user_id: {user_id}"
            , f"revoked_sessions: {must_revoke_sessions}"
            , f"actor: {actor}"
        )
        return user


    @staticmethod
    def delete_user(session: Session, user_id: UUID, actor: str) -> None:
        user = (
            session.query(USER_MODEL)
            .filter(
                USER_MODEL.id == user_id
                , USER_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not user:
            logger.warn(
                "SettingService.delete_user: user not found"
                , f"user_id: {user_id}"
                , f"actor: {actor}"
            )
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "User not found."
            )
        now_utc               = utc_now_naive()
        user.is_active        = False
        user.token_version    = (user.token_version or 0) + 1
        user.status_code      = STATUS_CODE_ENUM.DELETED.value
        user.deleted_by       = actor
        user.deleted_datetime = now_utc
        session.query(REFRESH_TOKEN_MODEL).filter(
            REFRESH_TOKEN_MODEL.user_id == user.id
            , REFRESH_TOKEN_MODEL.revoked.is_(False)
        ).update({
            "revoked"            : True
            , "revoked_datetime" : now_utc
            , "revoke_reason"    : "ADMIN_USER_DELETED"
            , "updated_by"       : actor
        })
        session.commit()
        logger.info(
            "SettingService.delete_user: soft-deleted and sessions revoked"
            , f"user_id: {user_id}"
            , f"actor: {actor}"
        )


    @staticmethod
    def _role_user_counts(session: Session) -> Dict[str, int]:
        rows = (
            session.query(USER_MODEL.role_code, func.count(USER_MODEL.id))
            .filter(USER_MODEL.deleted_datetime.is_(None))
            .group_by(USER_MODEL.role_code)
            .all()
        )
        return {code: cnt for code, cnt in rows}


    @classmethod
    def list_roles(cls, session: Session) -> List[RoleResponse]:
        roles = (
            session.query(ROLE_MODEL)
            .filter(ROLE_MODEL.deleted_datetime.is_(None))
            .order_by(ROLE_MODEL.code)
            .all()
        )
        counts = cls._role_user_counts(session)
        out: List[RoleResponse] = []
        for r in roles:
            perms = PermissionService.get_role_permissions(session, r.code)
            out.append(
                RoleResponse(
                    id            = r.id
                    , code        = r.code
                    , name        = r.name
                    , description = r.description
                    , status_code = r.status_code
                    , user_count  = counts.get(r.code, 0)
                    , permissions = [RolePermissionResponse.model_validate(p) for p in perms]
                )
            )
        return out


    @classmethod
    def create_role(cls, session: Session, payload: RoleCreate, actor: str) -> RoleResponse:
        code = (payload.code or "").strip().upper() or _generate_role_code(payload.name)
        existing = session.query(ROLE_MODEL).filter(ROLE_MODEL.code == code).first()
        if existing:
            if payload.code:
                logger.warn(
                    "SettingService.create_role: duplicate role code"
                    , f"code: {code}"
                    , f"actor: {actor}"
                )
                raise HTTPException(
                    status_code = status.HTTP_409_CONFLICT
                    , detail    = "Role code already exists."
                )
            code = f"{code[:42]}_{uuid4().hex[:6].upper()}"

        role = ROLE_MODEL(
            code          = code
            , name        = payload.name
            , description = payload.description
            , created_by  = actor
        )
        session.add(role)
        session.commit()
        session.refresh(role)
        logger.info(
            "SettingService.create_role: created"
            , f"role_id: {role.id}"
            , f"code: {role.code}"
            , f"actor: {actor}"
        )

        perms = PermissionService.set_role_permissions(
            session       = session
            , role_code   = role.code
            , permissions = payload.permissions
            , username    = actor
        )
        return RoleResponse(
            id            = role.id
            , code        = role.code
            , name        = role.name
            , description = role.description
            , status_code = role.status_code
            , user_count  = 0
            , permissions = [RolePermissionResponse.model_validate(p) for p in perms]
        )


    @classmethod
    def update_role(
        cls
        , session   : Session
        , role_code : str
        , payload   : RoleUpdate
        , actor     : str
    ) -> RoleResponse:
        role = (
            session.query(ROLE_MODEL)
            .filter(
                ROLE_MODEL.code == role_code
                , ROLE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not role:
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = f"Role '{role_code}' not found."
            )
        if is_admin_role(role.code):
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = f"System {role.code} role cannot be modified."
            )

        updates = payload.model_dump(exclude_unset = True, exclude = {"permissions"})
        for k, v in updates.items():
            setattr(role, k, v)
        role.updated_by       = actor
        role.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(role)

        if payload.permissions is not None:
            perms = PermissionService.set_role_permissions(
                session       = session
                , role_code   = role.code
                , permissions = payload.permissions
                , username    = actor
            )
        else:
            perms = PermissionService.get_role_permissions(session, role.code)

        counts = cls._role_user_counts(session)
        return RoleResponse(
            id            = role.id
            , code        = role.code
            , name        = role.name
            , description = role.description
            , status_code = role.status_code
            , user_count  = counts.get(role.code, 0)
            , permissions = [RolePermissionResponse.model_validate(p) for p in perms]
        )


    @classmethod
    def delete_role(cls, session: Session, role_code: str, actor: str) -> None:
        role = (
            session.query(ROLE_MODEL)
            .filter(
                ROLE_MODEL.code == role_code
                , ROLE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not role:
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = f"Role '{role_code}' not found."
            )
        if is_admin_role(role.code):
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = f"System {role.code} role cannot be deleted."
            )

        assigned = (
            session.query(USER_MODEL.id)
            .filter(
                USER_MODEL.role_code == role.code
                , USER_MODEL.deleted_datetime.is_(None)
            )
            .count()
        )
        if assigned > 0:
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = f"Cannot delete role '{role.code}' because {assigned} user(s) are assigned to it."
            )

        role.status_code      = STATUS_CODE_ENUM.DELETED.value
        role.deleted_by       = actor
        role.deleted_datetime = utc_now_naive()
        session.commit()
        logger.info(
            "SettingService.delete_role: soft-deleted"
            , f"role_code: {role_code}"
            , f"actor: {actor}"
        )


    @staticmethod
    def list_login_history(
        session        : Session
        , username     : Optional[str]  = None
        , user_id      : Optional[UUID] = None
        , login_status : Optional[str]  = None
        , start_date   : Optional[date] = None
        , end_date     : Optional[date] = None
        , limit        : int            = 100
        , offset       : int            = 0
    ) -> Tuple[List[LoginHistoryResponse], int]:
        query = session.query(AUTH_AUDIT_LOG_MODEL).filter(
            AUTH_AUDIT_LOG_MODEL.event_type.in_(["LOGIN_SUCCESS", "LOGIN_FAILED"])
        )
        if username:
            query = query.filter(AUTH_AUDIT_LOG_MODEL.username.ilike(f"%{username}%"))
        if user_id:
            query = query.filter(AUTH_AUDIT_LOG_MODEL.user_id == user_id)
        if login_status:
            query = query.filter(AUTH_AUDIT_LOG_MODEL.event_status == login_status)
        if start_date:
            query = query.filter(AUTH_AUDIT_LOG_MODEL.created_datetime >= datetime.combine(start_date, time.min))
        if end_date:
            query = query.filter(AUTH_AUDIT_LOG_MODEL.created_datetime <= datetime.combine(end_date, time.max))

        total = query.count()
        rows  = (
            query.order_by(AUTH_AUDIT_LOG_MODEL.created_datetime.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        items = [
            LoginHistoryResponse(
                id               = row.id
                , user_id        = row.user_id
                , username       = row.username or ""
                , ip_address     = row.ip_address
                , user_agent     = row.user_agent
                , login_status   = row.event_status
                , failure_reason = row.detail
                , login_datetime = row.created_datetime
            )
            for row in rows
        ]
        return items, total


    @staticmethod
    def list_report_types(session: Session) -> List[REPORT_TYPE_MODEL]:
        return (
            session.query(REPORT_TYPE_MODEL)
            .filter(
                REPORT_TYPE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , REPORT_TYPE_MODEL.deleted_datetime.is_(None)
            )
            .order_by(REPORT_TYPE_MODEL.record_order, REPORT_TYPE_MODEL.code)
            .all()
        )


    @classmethod
    def update_all_report_types(
        cls
        , session        : Session
        , username       : str
        , day_start_time : Optional[str]  = None
        , allow_print    : Optional[bool] = None
        , allow_excel    : Optional[bool] = None
    ) -> List[REPORT_TYPE_MODEL]:
        rows = cls.list_report_types(session)
        now  = utc_now_naive()
        for r in rows:
            if day_start_time is not None:
                r.day_start_time = day_start_time
            if allow_print is not None:
                r.allow_print = allow_print
            if allow_excel is not None:
                r.allow_excel = allow_excel
            r.updated_by       = username
            r.updated_datetime = now
        session.commit()
        return cls.list_report_types(session)


    @staticmethod
    def _clean_category_options(opts: Optional[List[str]]) -> Optional[List[str]]:
        if opts is None:
            return None
        cleaned: List[str] = []
        seen = set()
        for raw in opts:
            val = ",".join(part.strip().upper() for part in str(raw or "").split(",") if part.strip())
            if val and val not in seen:
                seen.add(val)
                cleaned.append(val)
        return cleaned if cleaned else None


    @staticmethod
    def update_report_type(
        session                   : Session
        , code                    : str
        , username                : str
        , day_start_time          : Optional[str]       = None
        , allow_print             : Optional[bool]      = None
        , allow_excel             : Optional[bool]      = None
        , category_options        : Optional[List[str]] = None
        , update_category_options : bool                = False
    ) -> REPORT_TYPE_MODEL:
        row = (
            session.query(REPORT_TYPE_MODEL)
            .filter(
                REPORT_TYPE_MODEL.code == code.strip().upper()
                , REPORT_TYPE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , REPORT_TYPE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "Report type not found."
            )
        if day_start_time is not None:
            row.day_start_time = day_start_time
        if allow_print is not None:
            row.allow_print = allow_print
        if allow_excel is not None:
            row.allow_excel = allow_excel
        if update_category_options:
            row.category_options = SettingService._clean_category_options(category_options)
        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        return row


    # --- Shifts (base_data.shift) ---
    @staticmethod
    def _shift_usage_counts(session: Session) -> Dict[str, int]:
        rows = (
            session.query(PATIENT_DISPENSING_MODEL.shift_code, func.count(PATIENT_DISPENSING_MODEL.id))
            .filter(
                PATIENT_DISPENSING_MODEL.shift_code.isnot(None)
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .group_by(PATIENT_DISPENSING_MODEL.shift_code)
            .all()
        )
        return {code: count for code, count in rows}

    @staticmethod
    def _shift_usage_count(session: Session, code: str) -> int:
        return (
            session.query(func.count(PATIENT_DISPENSING_MODEL.id))
            .filter(
                PATIENT_DISPENSING_MODEL.shift_code == code
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .scalar()
        ) or 0

    @staticmethod
    def _get_shift(session: Session, shift_id: UUID) -> SHIFT_MODEL:
        row = (
            session.query(SHIFT_MODEL)
            .filter(
                SHIFT_MODEL.id == shift_id
                , SHIFT_MODEL.deleted_datetime.is_(None)
                , SHIFT_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Shift not found.")
        return row

    @classmethod
    def list_shifts(cls, session: Session, include_inactive: bool = True) -> List[ShiftSettingResponse]:
        query = session.query(SHIFT_MODEL).filter(
            SHIFT_MODEL.deleted_datetime.is_(None)
            , SHIFT_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
        )
        if not include_inactive:
            query = query.filter(SHIFT_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
        rows   = query.order_by(SHIFT_MODEL.record_order, SHIFT_MODEL.code).all()
        counts = cls._shift_usage_counts(session)
        result = []
        for s in rows:
            res             = ShiftSettingResponse.model_validate(s)
            res.usage_count = counts.get(s.code, 0)
            result.append(res)
        return result

    @classmethod
    def create_shift(cls, session: Session, payload: ShiftCreate, username: str) -> ShiftSettingResponse:
        code = payload.code.strip().upper()
        if payload.status_code not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "status_code must be ACTIVE or INACTIVE."
            )
        if session.query(SHIFT_MODEL.id).filter(SHIFT_MODEL.code == code).first():
            raise HTTPException(status_code = status.HTTP_409_CONFLICT, detail = "Shift code already exists.")

        row = SHIFT_MODEL(
            code           = code
            , name         = payload.name.strip()
            , name_kh      = payload.name_kh.strip()
            , start_time   = payload.start_time
            , end_time     = payload.end_time
            , record_order = payload.record_order
            , status_code  = payload.status_code
            , created_by   = username
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        logger.info("SettingService.create_shift: created", f"code: {row.code}", f"username: {username}")
        res             = ShiftSettingResponse.model_validate(row)
        res.usage_count = 0
        return res

    @classmethod
    def update_shift(cls, session: Session, shift_id: UUID, payload: ShiftUpdate, username: str) -> ShiftSettingResponse:
        row  = cls._get_shift(session, shift_id)
        data = payload.model_dump(exclude_unset = True)

        if "status_code" in data:
            if data["status_code"] is None:
                data.pop("status_code")
            elif data["status_code"] not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
                raise HTTPException(
                    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                    , detail    = "status_code must be ACTIVE or INACTIVE."
                )

        for field, value in data.items():
            if field in ("name", "name_kh") and isinstance(value, str):
                value = value.strip()
            setattr(row, field, value)

        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        logger.info("SettingService.update_shift: updated", f"code: {row.code}", f"username: {username}")
        res             = ShiftSettingResponse.model_validate(row)
        res.usage_count = cls._shift_usage_count(session, row.code)
        return res

    @classmethod
    def delete_shift(cls, session: Session, shift_id: UUID, username: str) -> dict:
        row = cls._get_shift(session, shift_id)
        if cls._shift_usage_count(session, row.code) > 0:
            raise HTTPException(
                status_code = status.HTTP_409_CONFLICT
                , detail    = "This shift is used by dispensing records. Deactivate it instead."
            )
        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.deleted_by       = username
        row.deleted_datetime = utc_now_naive()
        session.commit()
        logger.info("SettingService.delete_shift: deleted", f"code: {row.code}", f"username: {username}")
        return {"id": str(row.id), "deleted": True}

    # --- Payment Methods (base_data.payment_method) ---
    @staticmethod
    def _payment_method_usage_counts(session: Session) -> Dict[str, int]:
        rows = (
            session.query(PATIENT_DISPENSING_MODEL.payment_code, func.count(PATIENT_DISPENSING_MODEL.id))
            .filter(
                PATIENT_DISPENSING_MODEL.payment_code.isnot(None)
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .group_by(PATIENT_DISPENSING_MODEL.payment_code)
            .all()
        )
        return {code: count for code, count in rows}

    @staticmethod
    def _payment_method_usage_count(session: Session, code: str) -> int:
        return (
            session.query(func.count(PATIENT_DISPENSING_MODEL.id))
            .filter(
                PATIENT_DISPENSING_MODEL.payment_code == code
                , PATIENT_DISPENSING_MODEL.deleted_datetime.is_(None)
                , PATIENT_DISPENSING_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .scalar()
        ) or 0

    @staticmethod
    def _get_payment_method(session: Session, payment_method_id: UUID) -> PAYMENT_METHOD_MODEL:
        row = (
            session.query(PAYMENT_METHOD_MODEL)
            .filter(
                PAYMENT_METHOD_MODEL.id == payment_method_id
                , PAYMENT_METHOD_MODEL.deleted_datetime.is_(None)
                , PAYMENT_METHOD_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Payment method not found.")
        return row

    @classmethod
    def list_payment_methods(cls, session: Session, include_inactive: bool = True) -> List[PaymentMethodSettingResponse]:
        query = session.query(PAYMENT_METHOD_MODEL).filter(
            PAYMENT_METHOD_MODEL.deleted_datetime.is_(None)
            , PAYMENT_METHOD_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
        )
        if not include_inactive:
            query = query.filter(PAYMENT_METHOD_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
        rows   = query.order_by(PAYMENT_METHOD_MODEL.record_order, PAYMENT_METHOD_MODEL.code).all()
        counts = cls._payment_method_usage_counts(session)
        result = []
        for pm in rows:
            res             = PaymentMethodSettingResponse.model_validate(pm)
            res.usage_count = counts.get(pm.code, 0)
            result.append(res)
        return result

    @classmethod
    def create_payment_method(cls, session: Session, payload: PaymentMethodCreate, username: str) -> PaymentMethodSettingResponse:
        code = payload.code.strip().upper()
        if payload.status_code not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "status_code must be ACTIVE or INACTIVE."
            )
        if session.query(PAYMENT_METHOD_MODEL.id).filter(PAYMENT_METHOD_MODEL.code == code).first():
            raise HTTPException(status_code = status.HTTP_409_CONFLICT, detail = "Payment method code already exists.")

        row = PAYMENT_METHOD_MODEL(
            code           = code
            , name         = payload.name.strip()
            , name_kh      = payload.name_kh.strip()
            , hint         = payload.hint.strip() if payload.hint else None
            , hint_kh      = payload.hint_kh.strip() if payload.hint_kh else None
            , badge_color  = payload.badge_color
            , record_order = payload.record_order
            , status_code  = payload.status_code
            , created_by   = username
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        logger.info("SettingService.create_payment_method: created", f"code: {row.code}", f"username: {username}")
        res             = PaymentMethodSettingResponse.model_validate(row)
        res.usage_count = 0
        return res

    @classmethod
    def update_payment_method(
        cls
        , session           : Session
        , payment_method_id : UUID
        , payload           : PaymentMethodUpdate
        , username          : str
    ) -> PaymentMethodSettingResponse:
        row  = cls._get_payment_method(session, payment_method_id)
        data = payload.model_dump(exclude_unset = True)

        if "status_code" in data:
            if data["status_code"] is None:
                data.pop("status_code")
            elif data["status_code"] not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
                raise HTTPException(
                    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                    , detail    = "status_code must be ACTIVE or INACTIVE."
                )

        for field, value in data.items():
            if field in ("name", "name_kh", "hint", "hint_kh") and isinstance(value, str):
                value = value.strip() or (None if field in ("hint", "hint_kh") else value.strip())
            setattr(row, field, value)

        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        logger.info("SettingService.update_payment_method: updated", f"code: {row.code}", f"username: {username}")
        res             = PaymentMethodSettingResponse.model_validate(row)
        res.usage_count = cls._payment_method_usage_count(session, row.code)
        return res

    @classmethod
    def delete_payment_method(cls, session: Session, payment_method_id: UUID, username: str) -> dict:
        row = cls._get_payment_method(session, payment_method_id)
        if cls._payment_method_usage_count(session, row.code) > 0:
            raise HTTPException(
                status_code = status.HTTP_409_CONFLICT
                , detail    = "This payment method is used by dispensing records. Deactivate it instead."
            )
        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.deleted_by       = username
        row.deleted_datetime = utc_now_naive()
        session.commit()
        logger.info("SettingService.delete_payment_method: deleted", f"code: {row.code}", f"username: {username}")
        return {"id": str(row.id), "deleted": True}

    # --- Doctors (base_data.doctor) ---

    @staticmethod
    def _get_doctor(session: Session, doctor_id: UUID) -> DOCTOR_MODEL:
        row = (
            session.query(DOCTOR_MODEL)
            .filter(
                DOCTOR_MODEL.id == doctor_id
                , DOCTOR_MODEL.deleted_datetime.is_(None)
                , DOCTOR_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Doctor not found.")
        return row

    @staticmethod
    def list_doctors(session: Session, include_inactive: bool = True) -> List[DoctorSettingResponse]:
        query = session.query(DOCTOR_MODEL).filter(
            DOCTOR_MODEL.deleted_datetime.is_(None)
            , DOCTOR_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
        )
        if not include_inactive:
            query = query.filter(DOCTOR_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value)
        rows = query.order_by(DOCTOR_MODEL.record_order, DOCTOR_MODEL.code).all()
        return [DoctorSettingResponse.model_validate(d) for d in rows]

    @staticmethod
    def create_doctor(session: Session, payload: DoctorCreate, username: str) -> DoctorSettingResponse:
        code = payload.code.strip().upper()
        if payload.status_code not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "status_code must be ACTIVE or INACTIVE."
            )
        if session.query(DOCTOR_MODEL.id).filter(DOCTOR_MODEL.code == code).first():
            raise HTTPException(status_code = status.HTTP_409_CONFLICT, detail = "Doctor code already exists.")

        row = DOCTOR_MODEL(
            code           = code
            , name         = payload.name.strip()
            , name_kh      = payload.name_kh.strip()
            , sex          = payload.sex
            , record_order = payload.record_order
            , status_code  = payload.status_code
            , created_by   = username
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        logger.info("SettingService.create_doctor: created", f"code: {row.code}", f"username: {username}")
        return DoctorSettingResponse.model_validate(row)

    @classmethod
    def update_doctor(
        cls
        , session   : Session
        , doctor_id : UUID
        , payload   : DoctorUpdate
        , username  : str
    ) -> DoctorSettingResponse:
        row  = cls._get_doctor(session, doctor_id)
        data = payload.model_dump(exclude_unset = True)

        if "status_code" in data:
            if data["status_code"] is None:
                data.pop("status_code")
            elif data["status_code"] not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
                raise HTTPException(
                    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                    , detail    = "status_code must be ACTIVE or INACTIVE."
                )

        for field, value in data.items():
            if field in ("name", "name_kh") and isinstance(value, str):
                value = value.strip()
            setattr(row, field, value)

        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        logger.info("SettingService.update_doctor: updated", f"code: {row.code}", f"username: {username}")
        return DoctorSettingResponse.model_validate(row)

    @classmethod
    def delete_doctor(cls, session: Session, doctor_id: UUID, username: str) -> dict:
        row = cls._get_doctor(session, doctor_id)
        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.deleted_by       = username
        row.deleted_datetime = utc_now_naive()
        session.commit()
        logger.info("SettingService.delete_doctor: deleted", f"code: {row.code}", f"username: {username}")
        return {"id": str(row.id), "deleted": True}


    # --- App Settings (base_data.app_setting) ---
    _APP_SETTING_META: Dict[str, Tuple[str, str]] = {
        "idle_timeout_minutes" : ("2", "Auto-logout timeout in minutes after user inactivity (0 = disabled)")
        , "default_lang"       : ("km", "System default UI language for all users (km | en)")
        , "default_theme"      : ("light", "System default UI brightness theme (light | system | dark)")
        , "default_style"      : ("white", "System default UI color style")
        , "default_font_size"  : ("md", "System default UI font size (xs | sm | md | lg)")
        , "default_font_family": ("kantumruy-pro", "System default Khmer UI font family")
        , "default_menu_type"  : ("expanded", "System default menu layout (compact | expanded | top)")
        , "default_table_layout": ("classic", "System default table layout (classic | compact)")
    }

    @classmethod
    def get_app_settings(cls, session: Session) -> AppSettingResponse:
        vals: Dict[str, str] = {k: default for k, (default, _) in cls._APP_SETTING_META.items()}
        try:
            rows = (
                session.query(APP_SETTING_MODEL)
                .filter(
                    APP_SETTING_MODEL.key.in_(list(cls._APP_SETTING_META.keys()))
                    , APP_SETTING_MODEL.deleted_datetime.is_(None)
                )
                .all()
            )
            for row in rows:
                if row.value is not None and row.key in vals:
                    vals[row.key] = str(row.value).strip()
        except Exception:
            session.rollback()

        idle_minutes = 2
        try:
            parsed = int(vals["idle_timeout_minutes"])
            if 0 <= parsed <= 1440:
                idle_minutes = parsed
        except (ValueError, TypeError):
            pass

        return AppSettingResponse(
            idle_timeout_minutes   = idle_minutes
            , default_lang         = vals["default_lang"] if vals["default_lang"] in ("km", "en") else "km"
            , default_theme        = vals["default_theme"] if vals["default_theme"] in ("light", "system", "dark") else "light"
            , default_style        = vals["default_style"] if vals["default_style"] in ("white", "navy", "navy-glass", "ocean", "sand", "sky", "sky-glass", "aurora", "emerald", "slate") else "white"
            , default_font_size    = vals["default_font_size"] if vals["default_font_size"] in ("xs", "sm", "md", "lg") else "md"
            , default_font_family  = vals["default_font_family"] if vals["default_font_family"] in ("noto-sans-khmer", "kantumruy-pro", "battambang", "hanuman", "koulen", "noto-serif-khmer") else "kantumruy-pro"
            , default_menu_type    = vals["default_menu_type"] if vals["default_menu_type"] in ("compact", "expanded", "top") else "expanded"
            , default_table_layout = vals["default_table_layout"] if vals["default_table_layout"] in ("classic", "compact") else "classic"
        )

    @classmethod
    def update_app_settings(cls, session: Session, payload: AppSettingUpdate, username: str) -> AppSettingResponse:
        now  = utc_now_naive()
        data = payload.model_dump(exclude_unset = True)
        for key, value in data.items():
            if value is None or key not in cls._APP_SETTING_META:
                continue
            _, desc = cls._APP_SETTING_META[key]
            row = (
                session.query(APP_SETTING_MODEL)
                .filter(APP_SETTING_MODEL.key == key)
                .first()
            )
            if row:
                row.value            = str(value)
                row.status_code      = STATUS_CODE_ENUM.ACTIVE.value
                row.deleted_datetime = None
                row.deleted_by       = None
                row.updated_by       = username
                row.updated_datetime = now
            else:
                session.add(
                    APP_SETTING_MODEL(
                        key           = key
                        , value       = str(value)
                        , description = desc
                        , status_code = STATUS_CODE_ENUM.ACTIVE.value
                        , created_by  = username
                    )
                )
        session.commit()
        logger.info("SettingService.update_app_settings: updated", f"keys: {list(data.keys())}", f"username: {username}")
        return cls.get_app_settings(session)


    # --- Cloudflare R2 Storage Accounts (base_data.storage_account) ---
    @staticmethod
    def _resolve_r2_endpoint(account_id: Optional[str], endpoint_url: Optional[str]) -> str:
        ep = (endpoint_url or "").strip().rstrip("/")
        if ep:
            return ep
        aid = (account_id or "").strip()
        if aid:
            return f"https://{aid}.r2.cloudflarestorage.com"
        raise HTTPException(
            status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
            , detail    = "Provide either account_id or endpoint_url."
        )

    @staticmethod
    def _storage_file_counts(session: Session) -> Dict[UUID, int]:
        rows = (
            session.query(FILE_OBJECT_MODEL.storage_account_id, func.count(FILE_OBJECT_MODEL.id))
            .filter(
                FILE_OBJECT_MODEL.storage_account_id.isnot(None)
                , FILE_OBJECT_MODEL.deleted_datetime.is_(None)
            )
            .group_by(FILE_OBJECT_MODEL.storage_account_id)
            .all()
        )
        return {aid: cnt for aid, cnt in rows}

    @staticmethod
    def _to_storage_response(row: STORAGE_ACCOUNT_MODEL, file_count: int = 0) -> StorageAccountResponse:
        plain_secret = ""
        try:
            plain_secret = decrypt_secret(row.secret_access_key_enc)
        except Exception:
            plain_secret = ""
        return StorageAccountResponse(
            id                         = row.id
            , code                     = row.code
            , name                     = row.name
            , provider                 = row.provider
            , account_id               = row.account_id
            , endpoint_url             = row.endpoint_url
            , bucket_name              = row.bucket_name
            , access_key_id            = row.access_key_id
            , secret_key_masked        = mask_secret(plain_secret) if plain_secret else "••••••••"
            , region                   = row.region
            , presigned_expire_seconds = row.presigned_expire_seconds
            , is_default               = bool(row.is_default)
            , note                     = row.note
            , status_code              = row.status_code
            , file_count               = file_count
        )

    @staticmethod
    def _get_storage_account(session: Session, account_id: UUID) -> STORAGE_ACCOUNT_MODEL:
        row = (
            session.query(STORAGE_ACCOUNT_MODEL)
            .filter(
                STORAGE_ACCOUNT_MODEL.id == account_id
                , STORAGE_ACCOUNT_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Storage account not found.")
        return row

    @classmethod
    def list_storage_accounts(cls, session: Session) -> List[StorageAccountResponse]:
        rows = (
            session.query(STORAGE_ACCOUNT_MODEL)
            .filter(
                STORAGE_ACCOUNT_MODEL.deleted_datetime.is_(None)
                , STORAGE_ACCOUNT_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
            .order_by(STORAGE_ACCOUNT_MODEL.is_default.desc(), STORAGE_ACCOUNT_MODEL.created_datetime.asc())
            .all()
        )
        counts = cls._storage_file_counts(session)
        return [cls._to_storage_response(r, counts.get(r.id, 0)) for r in rows]

    @classmethod
    def create_storage_account(
        cls
        , session  : Session
        , payload  : StorageAccountCreate
        , username : str
    ) -> StorageAccountResponse:
        endpoint_url = cls._resolve_r2_endpoint(payload.account_id, payload.endpoint_url)
        raw_code     = (payload.code or "").strip().upper()
        if not raw_code:
            slug     = re.sub(r"[^A-Z0-9]+", "_", payload.name.upper()).strip("_")[:30] or "R2"
            raw_code = f"{slug}_{uuid4().hex[:6].upper()}"

        dup = session.query(STORAGE_ACCOUNT_MODEL).filter(STORAGE_ACCOUNT_MODEL.code == raw_code).first()
        if dup:
            raise HTTPException(status_code = status.HTTP_409_CONFLICT, detail = "Storage account code already exists.")

        has_any_default = (
            session.query(STORAGE_ACCOUNT_MODEL.id)
            .filter(
                STORAGE_ACCOUNT_MODEL.is_default.is_(True)
                , STORAGE_ACCOUNT_MODEL.deleted_datetime.is_(None)
            )
            .first()
            is not None
        )
        make_default = bool(payload.is_default) or (not has_any_default)
        if make_default:
            session.query(STORAGE_ACCOUNT_MODEL).filter(
                STORAGE_ACCOUNT_MODEL.is_default.is_(True)
                , STORAGE_ACCOUNT_MODEL.deleted_datetime.is_(None)
            ).update({"is_default": False, "updated_by": username, "updated_datetime": utc_now_naive()})

        row = STORAGE_ACCOUNT_MODEL(
            code                       = raw_code
            , name                     = payload.name.strip()
            , provider                 = "CLOUDFLARE_R2"
            , account_id               = (payload.account_id or "").strip() or None
            , endpoint_url             = endpoint_url
            , bucket_name              = payload.bucket_name.strip()
            , access_key_id            = payload.access_key_id.strip()
            , secret_access_key_enc    = encrypt_secret(payload.secret_access_key.strip())
            , region                   = (payload.region or "auto").strip()
            , presigned_expire_seconds = payload.presigned_expire_seconds
            , is_default               = make_default
            , note                     = (payload.note or "").strip() or None
            , status_code              = STATUS_CODE_ENUM.ACTIVE.value
            , created_by               = username
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        R2ObjectService.invalidate_cache()
        logger.info("SettingService.create_storage_account: created", f"code: {row.code}", f"username: {username}")
        return cls._to_storage_response(row, 0)

    @classmethod
    def update_storage_account(
        cls
        , session    : Session
        , account_id : UUID
        , payload    : StorageAccountUpdate
        , username   : str
    ) -> StorageAccountResponse:
        row  = cls._get_storage_account(session, account_id)
        data = payload.model_dump(exclude_unset = True)

        if "status_code" in data:
            sc = data["status_code"]
            if sc is None:
                data.pop("status_code")
            elif sc not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
                raise HTTPException(
                    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                    , detail    = "status_code must be ACTIVE or INACTIVE."
                )

        if "name" in data and data["name"] is not None:
            row.name = data["name"].strip()
        if "account_id" in data:
            row.account_id = (data["account_id"] or "").strip() or None
        if "endpoint_url" in data or "account_id" in data:
            row.endpoint_url = cls._resolve_r2_endpoint(
                row.account_id
                , data.get("endpoint_url", row.endpoint_url)
            )
        if "bucket_name" in data and data["bucket_name"] is not None:
            row.bucket_name = data["bucket_name"].strip()
        if "access_key_id" in data and data["access_key_id"] is not None:
            row.access_key_id = data["access_key_id"].strip()
        if "secret_access_key" in data and data["secret_access_key"]:
            row.secret_access_key_enc = encrypt_secret(data["secret_access_key"].strip())
        if "region" in data and data["region"] is not None:
            row.region = data["region"].strip() or "auto"
        if "presigned_expire_seconds" in data and data["presigned_expire_seconds"] is not None:
            row.presigned_expire_seconds = data["presigned_expire_seconds"]
        if "note" in data:
            row.note = (data["note"] or "").strip() or None
        if "status_code" in data:
            row.status_code = data["status_code"]
            if row.status_code != STATUS_CODE_ENUM.ACTIVE.value:
                row.is_default = False

        if data.get("is_default") is True:
            if row.status_code != STATUS_CODE_ENUM.ACTIVE.value:
                raise HTTPException(
                    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                    , detail    = "Cannot set an inactive storage account as default."
                )
            session.query(STORAGE_ACCOUNT_MODEL).filter(
                STORAGE_ACCOUNT_MODEL.id != row.id
                , STORAGE_ACCOUNT_MODEL.is_default.is_(True)
                , STORAGE_ACCOUNT_MODEL.deleted_datetime.is_(None)
            ).update({"is_default": False, "updated_by": username, "updated_datetime": utc_now_naive()})
            row.is_default = True
        elif data.get("is_default") is False:
            row.is_default = False

        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        R2ObjectService.invalidate_cache(row.id)
        counts = cls._storage_file_counts(session)
        logger.info("SettingService.update_storage_account: updated", f"code: {row.code}", f"username: {username}")
        return cls._to_storage_response(row, counts.get(row.id, 0))

    @classmethod
    def delete_storage_account(cls, session: Session, account_id: UUID, username: str) -> dict:
        row    = cls._get_storage_account(session, account_id)
        counts = cls._storage_file_counts(session)
        used   = counts.get(row.id, 0)
        now    = utc_now_naive()

        if used > 0:
            row.status_code      = STATUS_CODE_ENUM.INACTIVE.value
            row.is_default       = False
            row.updated_by       = username
            row.updated_datetime = now
            session.commit()
            R2ObjectService.invalidate_cache(row.id)
            return {"id": str(row.id), "deleted": False, "deactivated": True, "file_count": used}

        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.is_default       = False
        row.deleted_by       = username
        row.deleted_datetime = now
        session.commit()
        R2ObjectService.invalidate_cache(row.id)
        return {"id": str(row.id), "deleted": True, "deactivated": False, "file_count": 0}

    @classmethod
    def test_storage_account(cls, session: Session, account_id: UUID) -> StorageAccountTestResult:
        row = cls._get_storage_account(session, account_id)
        ok, msg = R2ObjectService.test_connection(
            endpoint_url        = row.endpoint_url
            , access_key_id     = row.access_key_id
            , secret_access_key = decrypt_secret(row.secret_access_key_enc)
            , bucket_name       = row.bucket_name
            , region            = row.region
        )
        return StorageAccountTestResult(ok = ok, message = msg)


    # --- System Assets (base_data.system_asset, backed by Cloudflare R2) ---
    _ALLOWED_ASSET_MIMES = {
        "image/png"     : ".png"
        , "image/jpeg"  : ".jpg"
        , "image/webp"  : ".webp"
        , "image/svg+xml": ".svg"
    }
    _MAX_ASSET_BYTES = 5 * 1024 * 1024  # 5 MB

    @staticmethod
    def _preview_url_for_file(file_obj: Optional[FILE_OBJECT_MODEL]) -> Optional[str]:
        if not file_obj or not file_obj.path_code:
            return None
        api_prefix = settings.API_V1_STR.rstrip("/")
        ts = int(file_obj.created_datetime.timestamp()) if file_obj.created_datetime else 0
        suffix = f"?v={ts}" if ts else ""
        return f"{api_prefix}/files/preview/{file_obj.path_code}{suffix}"

    @classmethod
    def _to_asset_response(
        cls
        , row      : SYSTEM_ASSET_MODEL
        , file_map : Dict[UUID, FILE_OBJECT_MODEL]
    ) -> SystemAssetResponse:
        fobj      = file_map.get(row.file_object_id) if row.file_object_id else None
        r2_url    = cls._preview_url_for_file(fobj)
        is_custom = bool(r2_url)
        return SystemAssetResponse(
            id                 = row.id
            , code             = row.code
            , name             = row.name
            , name_kh          = row.name_kh
            , category         = row.category
            , url              = r2_url or row.default_url
            , default_url      = row.default_url
            , is_custom        = is_custom
            , file_size        = fobj.size if fobj else None
            , mime_type        = fobj.mime_type if fobj else None
            , record_order     = row.record_order
            , updated_datetime = row.updated_datetime or row.created_datetime
        )

    @classmethod
    def list_system_assets(cls, session: Session) -> List[SystemAssetResponse]:
        try:
            rows = (
                session.query(SYSTEM_ASSET_MODEL)
                .filter(
                    SYSTEM_ASSET_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    , SYSTEM_ASSET_MODEL.deleted_datetime.is_(None)
                )
                .order_by(SYSTEM_ASSET_MODEL.record_order, SYSTEM_ASSET_MODEL.code)
                .all()
            )
        except Exception:
            session.rollback()
            return []

        file_ids = [r.file_object_id for r in rows if r.file_object_id]
        file_map: Dict[UUID, FILE_OBJECT_MODEL] = {}
        if file_ids:
            files = (
                session.query(FILE_OBJECT_MODEL)
                .filter(
                    FILE_OBJECT_MODEL.id.in_(file_ids)
                    , FILE_OBJECT_MODEL.deleted_datetime.is_(None)
                )
                .all()
            )
            file_map = {f.id: f for f in files}
        return [cls._to_asset_response(r, file_map) for r in rows]

    @classmethod
    def get_public_assets(cls, session: Session) -> Dict[str, PublicAssetItem]:
        assets = cls.list_system_assets(session)
        return {
            a.code: PublicAssetItem(
                code          = a.code
                , url         = a.url
                , default_url = a.default_url
                , is_custom   = a.is_custom
            )
            for a in assets
        }

    @classmethod
    def upload_system_asset(
        cls
        , session      : Session
        , code         : str
        , content      : bytes
        , content_type : str
        , filename     : str
        , username     : str
    ) -> SystemAssetResponse:
        clean_code = code.strip().upper()
        row = (
            session.query(SYSTEM_ASSET_MODEL)
            .filter(
                SYSTEM_ASSET_MODEL.code == clean_code
                , SYSTEM_ASSET_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , SYSTEM_ASSET_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "System asset not found.")

        mime = (content_type or "").split(";")[0].strip().lower()
        ext  = cls._ALLOWED_ASSET_MIMES.get(mime)
        if not ext:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Unsupported image type. Allowed: PNG, JPEG, WEBP, SVG."
            )
        if not content or len(content) > cls._MAX_ASSET_BYTES:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Image must be non-empty and at most 5 MB."
            )

        file_obj = FileService.upload_and_register(
            session      = session
            , content    = content
            , filename   = filename or f"{clean_code.lower()}{ext}"
            , ext        = ext
            , mime_type  = mime
            , title      = row.name
            , module     = "assets"
            , created_by = username
        )
        row.file_object_id   = file_obj.id
        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        logger.info("SettingService.upload_system_asset: uploaded", f"code: {clean_code}", f"username: {username}")
        return cls._to_asset_response(row, {file_obj.id: file_obj})

    @classmethod
    def reset_system_asset(cls, session: Session, code: str, username: str) -> SystemAssetResponse:
        clean_code = code.strip().upper()
        row = (
            session.query(SYSTEM_ASSET_MODEL)
            .filter(
                SYSTEM_ASSET_MODEL.code == clean_code
                , SYSTEM_ASSET_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                , SYSTEM_ASSET_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "System asset not found.")

        row.file_object_id   = None
        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        logger.info("SettingService.reset_system_asset: reset to default", f"code: {clean_code}", f"username: {username}")
        return cls._to_asset_response(row, {})

    @classmethod
    def resolve_user_media_urls(cls, session: Session, user: USER_MODEL) -> Tuple[Optional[str], Optional[str]]:
        ids = [fid for fid in (getattr(user, "avatar_file_id", None), getattr(user, "cover_file_id", None)) if fid]
        if not ids:
            return None, None
        files = (
            session.query(FILE_OBJECT_MODEL)
            .filter(
                FILE_OBJECT_MODEL.id.in_(ids)
                , FILE_OBJECT_MODEL.deleted_datetime.is_(None)
            )
            .all()
        )
        fmap = {f.id: f for f in files}
        return (
            cls._preview_url_for_file(fmap.get(user.avatar_file_id)) if user.avatar_file_id else None
            , cls._preview_url_for_file(fmap.get(user.cover_file_id)) if user.cover_file_id else None
        )

    @classmethod
    def upload_user_media(
        cls
        , session      : Session
        , user         : USER_MODEL
        , kind         : str  # "avatar" | "cover"
        , content      : bytes
        , content_type : str
        , filename     : str
    ) -> Optional[str]:
        allowed = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
        mime    = (content_type or "").split(";")[0].strip().lower()
        ext     = allowed.get(mime)
        if not ext:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Unsupported image type. Allowed: PNG, JPEG, WEBP."
            )
        if not content or len(content) > cls._MAX_ASSET_BYTES:
            raise HTTPException(
                status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
                , detail    = "Image must be non-empty and at most 5 MB."
            )
        file_obj = FileService.upload_and_register(
            session      = session
            , content    = content
            , filename   = filename or f"{user.username}_{kind}{ext}"
            , ext        = ext
            , mime_type  = mime
            , title      = f"{user.username} {kind}"
            , module     = f"users/{kind}"
            , created_by = user.username
        )
        if kind == "avatar":
            user.avatar_file_id = file_obj.id
        else:
            user.cover_file_id = file_obj.id
        user.updated_by       = user.username
        user.updated_datetime = utc_now_naive()
        session.commit()


    # --- Response Messages (base_data.response_message) ---
    @staticmethod
    def list_response_messages(session: Session, search: Optional[str] = None) -> List[ResponseMessageResponse]:
        query = (
            session.query(RESPONSE_MESSAGE_MODEL)
            .filter(
                RESPONSE_MESSAGE_MODEL.deleted_datetime.is_(None)
                , RESPONSE_MESSAGE_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
        )
        if search:
            pat = f"%{search.strip()}%"
            query = query.filter(
                RESPONSE_MESSAGE_MODEL.code.ilike(pat)
                | RESPONSE_MESSAGE_MODEL.message_km.ilike(pat)
                | RESPONSE_MESSAGE_MODEL.message_en.ilike(pat)
            )
        rows = query.order_by(RESPONSE_MESSAGE_MODEL.http_status.asc(), RESPONSE_MESSAGE_MODEL.code.asc()).all()
        return [ResponseMessageResponse.model_validate(r) for r in rows]

    @staticmethod
    def create_response_message(session: Session, payload: ResponseMessageCreate, username: str) -> ResponseMessageResponse:
        code = payload.code.strip().upper()
        dup = session.query(RESPONSE_MESSAGE_MODEL).filter(RESPONSE_MESSAGE_MODEL.code == code).first()
        if dup:
            raise HTTPException(status_code = status.HTTP_409_CONFLICT, detail = "Response message code already exists.")
        row = RESPONSE_MESSAGE_MODEL(
            code            = code
            , http_status   = payload.http_status
            , level         = payload.level
            , message_km    = payload.message_km.strip()
            , message_en    = payload.message_en.strip()
            , match_pattern = (payload.match_pattern or "").strip() or None
            , description   = (payload.description or "").strip() or None
            , status_code   = STATUS_CODE_ENUM.ACTIVE.value
            , created_by    = username
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        ResponseMessageService.invalidate_cache()
        return ResponseMessageResponse.model_validate(row)

    @staticmethod
    def update_response_message(
        session      : Session
        , message_id : UUID
        , payload    : ResponseMessageUpdate
        , username   : str
    ) -> ResponseMessageResponse:
        row = (
            session.query(RESPONSE_MESSAGE_MODEL)
            .filter(
                RESPONSE_MESSAGE_MODEL.id == message_id
                , RESPONSE_MESSAGE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Response message not found.")
        data = payload.model_dump(exclude_unset = True)
        for field, value in data.items():
            if isinstance(value, str):
                value = value.strip() or None if field in ("match_pattern", "description") else value.strip()
            if field == "status_code" and value not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
                continue
            setattr(row, field, value)
        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        ResponseMessageService.invalidate_cache()
        return ResponseMessageResponse.model_validate(row)

    @staticmethod
    def delete_response_message(session: Session, message_id: UUID, username: str) -> dict:
        row = (
            session.query(RESPONSE_MESSAGE_MODEL)
            .filter(
                RESPONSE_MESSAGE_MODEL.id == message_id
                , RESPONSE_MESSAGE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Response message not found.")
        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.deleted_by       = username
        row.deleted_datetime = utc_now_naive()
        session.commit()
        ResponseMessageService.invalidate_cache()
        return {"id": str(row.id), "deleted": True}
        return cls._preview_url_for_file(file_obj)

    @staticmethod
    def delete_user_media(session: Session, user: USER_MODEL, kind: str) -> None:
        if kind == "avatar":
            user.avatar_file_id = None
        else:
            user.cover_file_id = None
        user.updated_by       = user.username
        user.updated_datetime = utc_now_naive()
        session.commit()


    # --- Response Messages (base_data.response_message) ---
    @staticmethod
    def list_response_messages(session: Session, search: Optional[str] = None) -> List[ResponseMessageResponse]:
        query = (
            session.query(RESPONSE_MESSAGE_MODEL)
            .filter(
                RESPONSE_MESSAGE_MODEL.deleted_datetime.is_(None)
                , RESPONSE_MESSAGE_MODEL.status_code != STATUS_CODE_ENUM.DELETED.value
            )
        )
        if search:
            pat = f"%{search.strip()}%"
            query = query.filter(
                RESPONSE_MESSAGE_MODEL.code.ilike(pat)
                | RESPONSE_MESSAGE_MODEL.message_km.ilike(pat)
                | RESPONSE_MESSAGE_MODEL.message_en.ilike(pat)
            )
        rows = query.order_by(RESPONSE_MESSAGE_MODEL.http_status.asc(), RESPONSE_MESSAGE_MODEL.code.asc()).all()
        return [ResponseMessageResponse.model_validate(r) for r in rows]

    @staticmethod
    def create_response_message(session: Session, payload: ResponseMessageCreate, username: str) -> ResponseMessageResponse:
        code = payload.code.strip().upper()
        dup = session.query(RESPONSE_MESSAGE_MODEL).filter(RESPONSE_MESSAGE_MODEL.code == code).first()
        if dup:
            raise HTTPException(status_code = status.HTTP_409_CONFLICT, detail = "Response message code already exists.")
        row = RESPONSE_MESSAGE_MODEL(
            code            = code
            , http_status   = payload.http_status
            , level         = payload.level
            , message_km    = payload.message_km.strip()
            , message_en    = payload.message_en.strip()
            , match_pattern = (payload.match_pattern or "").strip() or None
            , description   = (payload.description or "").strip() or None
            , status_code   = STATUS_CODE_ENUM.ACTIVE.value
            , created_by    = username
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        ResponseMessageService.invalidate_cache()
        return ResponseMessageResponse.model_validate(row)

    @staticmethod
    def update_response_message(
        session      : Session
        , message_id : UUID
        , payload    : ResponseMessageUpdate
        , username   : str
    ) -> ResponseMessageResponse:
        row = (
            session.query(RESPONSE_MESSAGE_MODEL)
            .filter(
                RESPONSE_MESSAGE_MODEL.id == message_id
                , RESPONSE_MESSAGE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Response message not found.")
        data = payload.model_dump(exclude_unset = True)
        for field, value in data.items():
            if isinstance(value, str):
                value = value.strip() or None if field in ("match_pattern", "description") else value.strip()
            if field == "status_code" and value not in (STATUS_CODE_ENUM.ACTIVE.value, STATUS_CODE_ENUM.INACTIVE.value):
                continue
            setattr(row, field, value)
        row.updated_by       = username
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        ResponseMessageService.invalidate_cache()
        return ResponseMessageResponse.model_validate(row)

    @staticmethod
    def delete_response_message(session: Session, message_id: UUID, username: str) -> dict:
        row = (
            session.query(RESPONSE_MESSAGE_MODEL)
            .filter(
                RESPONSE_MESSAGE_MODEL.id == message_id
                , RESPONSE_MESSAGE_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Response message not found.")
        row.status_code      = STATUS_CODE_ENUM.DELETED.value
        row.deleted_by       = username
        row.deleted_datetime = utc_now_naive()
        session.commit()
        ResponseMessageService.invalidate_cache()
        return {"id": str(row.id), "deleted": True}
