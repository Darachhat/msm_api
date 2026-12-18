from datetime import date
from typing   import List, Optional
from uuid     import UUID

from fastapi        import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps.auth_deps     import get_current_user, require_permission, require_roles
from app.core.db                import getSession
from app.core.enum              import PERMISSION_ACTION_ENUM, ROLE_CODE_ENUM, SERVICE_MODULE_ENUM
from app.models.data_model      import USER_MODEL
from app.schemas.auth_schema    import UserResponse
from app.schemas.base_schema    import IResponseBase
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
    , ReportTypeResponse
    , ReportTypeUpdate
    , ResponseMessageCreate
    , ResponseMessageResponse
    , ResponseMessageUpdate
    , RoleCreate
    , RolePermissionInput
    , RolePermissionResponse
    , RoleResponse
    , RoleUpdate
    , ServiceModuleResponse
    , ShiftCreate
    , ShiftSettingResponse
    , ShiftUpdate
    , StorageAccountCreate
    , StorageAccountResponse
    , StorageAccountTestResult
    , StorageAccountUpdate
    , SystemAssetResponse
    , TelegramConfigUpdate
    , TelegramTopicUpdate
    , UIConfigResponse
    , UIFontCreate
    , UIFontResponse
    , UIFontUpdate
    , UIStyleCreate
    , UIStyleResponse
    , UIStyleUpdate
    , UserCreateByAdmin
    , UserUpdateByAdmin
)
from app.services.permission_service    import PermissionService
from app.services.setting_service       import SettingService
from app.services.telegram_auth_service import TelegramAuthService

router = APIRouter()


# --- Users ---
@router.get(
    "/users"
    , response_model = IResponseBase[List[UserResponse]]
    , summary        = "List users"
)
def list_users(
    search         : Optional[str] = Query(None)
    , limit        : int           = Query(100, ge = 1, le = 500)
    , offset       : int           = Query(0, ge = 0)
    , session      : Session       = Depends(getSession)
    , current_user : USER_MODEL    = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    users = SettingService.list_users(session, search = search, limit = limit, offset = offset)
    return IResponseBase(data = [UserResponse.model_validate(u) for u in users])


@router.post(
    "/users"
    , response_model = IResponseBase[UserResponse]
    , summary        = "Create user"
)
def create_user(
    payload        : UserCreateByAdmin
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.WRITE)
    )
):
    user = SettingService.create_user(session, payload, current_user.username)
    return IResponseBase(
        data      = UserResponse.model_validate(user)
        , message = "User created"
    )


@router.put(
    "/users/{user_id}"
    , response_model = IResponseBase[UserResponse]
    , summary        = "Update user"
)
def update_user(
    user_id        : UUID
    , payload      : UserUpdateByAdmin
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.UPDATE)
    )
):
    user = SettingService.update_user(session, user_id, payload, current_user.username)
    return IResponseBase(
        data      = UserResponse.model_validate(user)
        , message = "User updated"
    )


@router.delete(
    "/users/{user_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Soft-delete user"
)
def delete_user(
    user_id        : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.DELETE)
    )
):
    SettingService.delete_user(session, user_id, current_user.username)
    return IResponseBase(
        data      = {"id": str(user_id)}
        , message = "User deleted"
    )


# --- Services & Roles / Permissions ---
@router.get(
    "/services"
    , response_model = IResponseBase[List[ServiceModuleResponse]]
    , summary        = "List controllable services"
)
def list_services(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    rows = PermissionService.list_services(session)
    return IResponseBase(data = [ServiceModuleResponse.model_validate(r) for r in rows])


@router.get(
    "/roles"
    , response_model = IResponseBase[List[RoleResponse]]
    , summary        = "List roles with service permissions"
)
def list_roles(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    return IResponseBase(data = SettingService.list_roles(session))


@router.post(
    "/roles"
    , response_model = IResponseBase[RoleResponse]
    , summary        = "Create role with service permissions"
)
def create_role(
    payload        : RoleCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.WRITE)
    )
):
    res = SettingService.create_role(session, payload, current_user.username)
    return IResponseBase(
        data      = res
        , message = "Role created"
    )


@router.put(
    "/roles/{role_code}"
    , response_model = IResponseBase[RoleResponse]
    , summary        = "Update role metadata and service permissions"
)
def update_role(
    role_code      : str
    , payload      : RoleUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.UPDATE)
    )
):
    res = SettingService.update_role(session, role_code, payload, current_user.username)
    return IResponseBase(
        data      = res
        , message = "Role updated"
    )


@router.delete(
    "/roles/{role_code}"
    , response_model = IResponseBase[dict]
    , summary        = "Soft-delete role (if not system role and no users assigned)"
)
def delete_role(
    role_code      : str
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.DELETE)
    )
):
    SettingService.delete_role(session, role_code, current_user.username)
    return IResponseBase(
        data      = {"code": role_code}
        , message = "Role deleted"
    )


@router.put(
    "/roles/{role_code}/permissions"
    , response_model = IResponseBase[List[RolePermissionResponse]]
    , summary        = "Set Read/Write/Update/Delete permissions for a role by service"
)
def set_role_permissions(
    role_code      : str
    , permissions  : List[RolePermissionInput]
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.UPDATE)
    )
):
    perms = PermissionService.set_role_permissions(session, role_code, permissions, current_user.username)
    return IResponseBase(
        data      = [RolePermissionResponse.model_validate(p) for p in perms]
        , message = "Role permissions updated"
    )


# --- Login History ---
@router.get(
    "/login-history"
    , response_model = IResponseBase[List[LoginHistoryResponse]]
    , summary        = "List login history"
)
def list_login_history(
    username       : Optional[str]  = Query(None)
    , user_id      : Optional[UUID] = Query(None)
    , login_status : Optional[str]  = Query(None, description = "SUCCESS | FAILED")
    , start_date   : Optional[date] = Query(None)
    , end_date     : Optional[date] = Query(None)
    , limit        : int            = Query(100, ge = 1, le = 500)
    , offset       : int            = Query(0, ge = 0)
    , session      : Session        = Depends(getSession)
    , current_user : USER_MODEL     = Depends(
        require_permission(SERVICE_MODULE_ENUM.SETTING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    rows, total = SettingService.list_login_history(
        session        = session
        , username     = username
        , user_id      = user_id
        , login_status = login_status
        , start_date   = start_date
        , end_date     = end_date
        , limit        = limit
        , offset       = offset
    )
    return IResponseBase(data = rows, total = total)


_require_super_admin = require_roles([ROLE_CODE_ENUM.SUPER_ADMIN.value])


# --- Report Types (day cutoff time in UTC+7) ---
@router.get(
    "/report-types"
    , response_model = IResponseBase[List[ReportTypeResponse]]
    , summary        = "List report types and their day cutoff time (UTC+7)"
)
def list_report_types(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    rows = SettingService.list_report_types(session)
    return IResponseBase(data = [ReportTypeResponse.model_validate(r) for r in rows])


@router.put(
    "/report-types/all"
    , response_model = IResponseBase[List[ReportTypeResponse]]
    , summary        = "Apply one day cutoff time (UTC+7) to all reports"
)
def update_all_report_types(
    payload        : ReportTypeUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    rows = SettingService.update_all_report_types(
        session
        , username       = current_user.username
        , day_start_time = payload.day_start_time
        , allow_print    = payload.allow_print
        , allow_excel    = payload.allow_excel
    )
    return IResponseBase(data = [ReportTypeResponse.model_validate(r) for r in rows], message = "Report settings updated")


@router.put(
    "/report-types/{code}"
    , response_model = IResponseBase[ReportTypeResponse]
    , summary        = "Update settings for one report type"
)
def update_report_type(
    code           : str
    , payload      : ReportTypeUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_report_type(
        session
        , code                    = code
        , username                = current_user.username
        , day_start_time          = payload.day_start_time
        , allow_print             = payload.allow_print
        , allow_excel             = payload.allow_excel
        , category_options        = payload.category_options
        , update_category_options = "category_options" in payload.model_fields_set
    )
    return IResponseBase(data = ReportTypeResponse.model_validate(row), message = "Report setting updated")


# --- Shifts (base_data.shift) ---
@router.get(
    "/shifts"
    , response_model = IResponseBase[List[ShiftSettingResponse]]
    , summary        = "List work shifts"
)
def list_shifts(
    include_inactive : bool       = Query(True)
    , session        : Session    = Depends(getSession)
    , current_user   : USER_MODEL = Depends(_require_super_admin)
):
    rows = SettingService.list_shifts(session, include_inactive = include_inactive)
    return IResponseBase(data = rows)


@router.post(
    "/shifts"
    , response_model = IResponseBase[ShiftSettingResponse]
    , summary        = "Create work shift"
)
def create_shift(
    payload        : ShiftCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.create_shift(session, payload, current_user.username)
    return IResponseBase(data = row, message = "Shift created")


@router.put(
    "/shifts/{shift_id}"
    , response_model = IResponseBase[ShiftSettingResponse]
    , summary        = "Update work shift"
)
def update_shift(
    shift_id       : UUID
    , payload      : ShiftUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_shift(session, shift_id, payload, current_user.username)
    return IResponseBase(data = row, message = "Shift updated")


@router.delete(
    "/shifts/{shift_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete work shift"
)
def delete_shift(
    shift_id       : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.delete_shift(session, shift_id, current_user.username)
    return IResponseBase(data = result, message = "Shift deleted")


# --- Payment Methods (base_data.payment_method) ---
@router.get(
    "/payment-methods"
    , response_model = IResponseBase[List[PaymentMethodSettingResponse]]
    , summary        = "List payment methods"
)
def list_payment_methods(
    include_inactive : bool       = Query(True)
    , session        : Session    = Depends(getSession)
    , current_user   : USER_MODEL = Depends(_require_super_admin)
):
    rows = SettingService.list_payment_methods(session, include_inactive = include_inactive)
    return IResponseBase(data = rows)


@router.post(
    "/payment-methods"
    , response_model = IResponseBase[PaymentMethodSettingResponse]
    , summary        = "Create payment method"
)
def create_payment_method(
    payload        : PaymentMethodCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.create_payment_method(session, payload, current_user.username)
    return IResponseBase(data = row, message = "Payment method created")


@router.put(
    "/payment-methods/{payment_method_id}"
    , response_model = IResponseBase[PaymentMethodSettingResponse]
    , summary        = "Update payment method"
)
def update_payment_method(
    payment_method_id : UUID
    , payload         : PaymentMethodUpdate
    , session         : Session    = Depends(getSession)
    , current_user    : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_payment_method(session, payment_method_id, payload, current_user.username)
    return IResponseBase(data = row, message = "Payment method updated")


@router.delete(
    "/payment-methods/{payment_method_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete payment method"
)
def delete_payment_method(
    payment_method_id : UUID
    , session         : Session    = Depends(getSession)
    , current_user    : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.delete_payment_method(session, payment_method_id, current_user.username)
    return IResponseBase(data = result, message = "Payment method deleted")


# --- Doctors (base_data.doctor) ---
@router.get(
    "/doctors"
    , response_model = IResponseBase[List[DoctorSettingResponse]]
    , summary        = "List doctors"
)
def list_doctors(
    include_inactive : bool       = Query(True)
    , session        : Session    = Depends(getSession)
    , current_user   : USER_MODEL = Depends(_require_super_admin)
):
    rows = SettingService.list_doctors(session, include_inactive = include_inactive)
    return IResponseBase(data = rows)


@router.post(
    "/doctors"
    , response_model = IResponseBase[DoctorSettingResponse]
    , summary        = "Create doctor"
)
def create_doctor(
    payload        : DoctorCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.create_doctor(session, payload, current_user.username)
    return IResponseBase(data = row, message = "Doctor created")


@router.put(
    "/doctors/{doctor_id}"
    , response_model = IResponseBase[DoctorSettingResponse]
    , summary        = "Update doctor"
)
def update_doctor(
    doctor_id      : UUID
    , payload      : DoctorUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_doctor(session, doctor_id, payload, current_user.username)
    return IResponseBase(data = row, message = "Doctor updated")


@router.delete(
    "/doctors/{doctor_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete doctor"
)
def delete_doctor(
    doctor_id      : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.delete_doctor(session, doctor_id, current_user.username)
    return IResponseBase(data = result, message = "Doctor deleted")


# --- App Settings (base_data.app_setting) ---
@router.get(
    "/app"
    , response_model = IResponseBase[AppSettingResponse]
    , summary        = "Get system-wide app settings (idle timeout, etc.)"
)
def get_app_settings(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(get_current_user)
):
    return IResponseBase(data = SettingService.get_app_settings(session))


@router.put(
    "/app"
    , response_model = IResponseBase[AppSettingResponse]
    , summary        = "Update system-wide app settings"
)
def update_app_settings(
    payload        : AppSettingUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    res = SettingService.update_app_settings(session, payload, current_user.username)
    return IResponseBase(data = res, message = "Settings updated")


# --- Cloudflare R2 Storage Accounts (base_data.storage_account) ---
@router.get(
    "/storage-accounts"
    , response_model = IResponseBase[List[StorageAccountResponse]]
    , summary        = "List Cloudflare R2 storage accounts"
)
def list_storage_accounts(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    return IResponseBase(data = SettingService.list_storage_accounts(session))


@router.post(
    "/storage-accounts"
    , response_model = IResponseBase[StorageAccountResponse]
    , status_code    = status.HTTP_201_CREATED
    , summary        = "Create a Cloudflare R2 storage account"
)
def create_storage_account(
    payload        : StorageAccountCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.create_storage_account(session, payload, current_user.username)
    return IResponseBase(data = row, message = "Storage account created")


@router.put(
    "/storage-accounts/{account_id}"
    , response_model = IResponseBase[StorageAccountResponse]
    , summary        = "Update a Cloudflare R2 storage account"
)
def update_storage_account(
    account_id     : UUID
    , payload      : StorageAccountUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_storage_account(session, account_id, payload, current_user.username)
    return IResponseBase(data = row, message = "Storage account updated")


@router.delete(
    "/storage-accounts/{account_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete or deactivate a Cloudflare R2 storage account"
)
def delete_storage_account(
    account_id     : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.delete_storage_account(session, account_id, current_user.username)
    return IResponseBase(data = result, message = "Storage account updated")


@router.post(
    "/storage-accounts/{account_id}/test"
    , response_model = IResponseBase[StorageAccountTestResult]
    , summary        = "Test connection to a Cloudflare R2 storage account"
)
def test_storage_account(
    account_id     : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.test_storage_account(session, account_id)
    return IResponseBase(data = result, message = result.message)


# --- System Assets (Branding & User Guide images backed by Cloudflare R2) ---
@router.get(
    "/assets"
    , response_model = IResponseBase[List[SystemAssetResponse]]
    , summary        = "List configurable system assets (logos, default avatar/cover, guide screenshots)"
)
def list_system_assets(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    return IResponseBase(data = SettingService.list_system_assets(session))


@router.post(
    "/assets/{code}/upload"
    , response_model = IResponseBase[SystemAssetResponse]
    , summary        = "Upload and replace a system asset image in Cloudflare R2"
)
async def upload_system_asset(
    code           : str
    , file         : UploadFile = File(...)
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    content = await file.read()
    row = SettingService.upload_system_asset(
        session        = session
        , code         = code
        , content      = content
        , content_type = file.content_type or ""
        , filename     = file.filename or f"{code.lower()}.png"
        , username     = current_user.username
    )
    return IResponseBase(data = row, message = "System asset updated")


@router.delete(
    "/assets/{code}"
    , response_model = IResponseBase[SystemAssetResponse]
    , summary        = "Reset a system asset back to its built-in default"
)
def reset_system_asset(
    code           : str
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.reset_system_asset(session, code, current_user.username)
    return IResponseBase(data = row, message = "System asset reset to default")


# --- Response Messages & Translations (base_data.response_message) ---
@router.get(
    "/response-messages"
    , response_model = IResponseBase[List[ResponseMessageResponse]]
    , summary        = "List DB-managed response codes and Khmer/English messages"
)
def list_response_messages(
    search         : Optional[str] = Query(None)
    , session      : Session       = Depends(getSession)
    , current_user : USER_MODEL    = Depends(_require_super_admin)
):
    return IResponseBase(data = SettingService.list_response_messages(session, search = search))


@router.post(
    "/response-messages"
    , response_model = IResponseBase[ResponseMessageResponse]
    , status_code    = status.HTTP_201_CREATED
    , summary        = "Create a response message translation"
)
def create_response_message(
    payload        : ResponseMessageCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.create_response_message(session, payload, current_user.username)
    return IResponseBase(data = row, message = "Response message created")


@router.put(
    "/response-messages/{message_id}"
    , response_model = IResponseBase[ResponseMessageResponse]
    , summary        = "Update a response message translation"
)
def update_response_message(
    message_id     : UUID
    , payload      : ResponseMessageUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_response_message(session, message_id, payload, current_user.username)
    return IResponseBase(data = row, message = "Response message updated")


@router.delete(
    "/response-messages/{message_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete a response message translation"
)
def delete_response_message(
    message_id     : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.delete_response_message(session, message_id, current_user.username)
    return IResponseBase(data = result, message = "Response message deleted")


# --- UI Preferences Catalog (public bootstrap + SUPER_ADMIN CRUD) ---
@router.get(
    "/ui-config"
    , response_model = IResponseBase[UIConfigResponse]
    , summary        = "Public UI preferences config (defaults, active styles, active fonts)"
)
def get_ui_config(session: Session = Depends(getSession)):
    return IResponseBase(data = SettingService.get_ui_config(session))


@router.get(
    "/ui-styles"
    , response_model = IResponseBase[List[UIStyleResponse]]
    , summary        = "List all UI color styles"
)
def list_ui_styles(
    include_inactive : bool       = Query(True)
    , session        : Session    = Depends(getSession)
    , current_user   : USER_MODEL = Depends(_require_super_admin)
):
    return IResponseBase(data = SettingService.list_ui_styles(session, include_inactive = include_inactive))


@router.post(
    "/ui-styles"
    , response_model = IResponseBase[UIStyleResponse]
    , status_code    = status.HTTP_201_CREATED
    , summary        = "Create a UI color style"
)
def create_ui_style(
    payload        : UIStyleCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.create_ui_style(session, payload, current_user.username)
    return IResponseBase(data = row, message = "UI style created")


@router.put(
    "/ui-styles/{style_id}"
    , response_model = IResponseBase[UIStyleResponse]
    , summary        = "Update a UI color style"
)
def update_ui_style(
    style_id       : UUID
    , payload      : UIStyleUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_ui_style(session, style_id, payload, current_user.username)
    return IResponseBase(data = row, message = "UI style updated")


@router.delete(
    "/ui-styles/{style_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete a UI color style"
)
def delete_ui_style(
    style_id       : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.delete_ui_style(session, style_id, current_user.username)
    return IResponseBase(data = result, message = "UI style deleted")


@router.get(
    "/ui-fonts"
    , response_model = IResponseBase[List[UIFontResponse]]
    , summary        = "List all UI fonts"
)
def list_ui_fonts(
    include_inactive : bool       = Query(True)
    , session        : Session    = Depends(getSession)
    , current_user   : USER_MODEL = Depends(_require_super_admin)
):
    return IResponseBase(data = SettingService.list_ui_fonts(session, include_inactive = include_inactive))


@router.post(
    "/ui-fonts"
    , response_model = IResponseBase[UIFontResponse]
    , status_code    = status.HTTP_201_CREATED
    , summary        = "Create a UI font"
)
def create_ui_font(
    payload        : UIFontCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.create_ui_font(session, payload, current_user.username)
    return IResponseBase(data = row, message = "UI font created")


@router.put(
    "/ui-fonts/{font_id}"
    , response_model = IResponseBase[UIFontResponse]
    , summary        = "Update a UI font"
)
def update_ui_font(
    font_id        : UUID
    , payload      : UIFontUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = SettingService.update_ui_font(session, font_id, payload, current_user.username)
    return IResponseBase(data = row, message = "UI font updated")


@router.delete(
    "/ui-fonts/{font_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete a UI font"
)
def delete_ui_font(
    font_id        : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    result = SettingService.delete_ui_font(session, font_id, current_user.username)
    return IResponseBase(data = result, message = "UI font deleted")


# --- Telegram Bot OTP Config (SUPER_ADMIN only) ---
@router.get(
    "/telegram"
    , response_model = IResponseBase[dict]
    , summary        = "Get Telegram Bot OTP configuration"
)
def get_telegram_config(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    return IResponseBase(data = TelegramAuthService.get_admin_config(session))


@router.put(
    "/telegram"
    , response_model = IResponseBase[dict]
    , summary        = "Update Telegram Bot OTP configuration (encrypts token)"
)
def update_telegram_config(
    payload        : TelegramConfigUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    login_flag = payload.login_otp_enabled if payload.login_otp_enabled is not None else payload.enabled
    cfg = TelegramAuthService.update_admin_config(
        session                 = session
        , actor                 = current_user.username
        , login_otp_enabled     = login_flag
        , login_sso_enabled     = payload.login_sso_enabled
        , notifications_enabled = payload.notifications_enabled
        , bot_token             = payload.bot_token
        , oidc_client_id        = payload.oidc_client_id
        , oidc_client_secret    = payload.oidc_client_secret
        , supergroup_chat_id    = payload.supergroup_chat_id
        , supergroup_title      = payload.supergroup_title
        , otp_expire_seconds    = payload.otp_expire_seconds
        , default_template      = payload.default_template
    )
    return IResponseBase(data = cfg, message = "Telegram configuration updated")


@router.post(
    "/telegram/webhook"
    , response_model = IResponseBase[dict]
    , summary        = "Register Telegram Bot webhook with Telegram API"
)
def register_telegram_webhook(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    res = TelegramAuthService.setup_webhook(session, current_user.username)
    return IResponseBase(data = res, message = "Telegram webhook registered")


@router.put(
    "/telegram/topics/{topic_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Update a Telegram Supergroup topic thread_id or enabled state"
)
def update_telegram_topic(
    topic_id       : UUID
    , payload      : TelegramTopicUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    row = TelegramAuthService.update_topic(session, topic_id, payload.model_dump(exclude_unset = True), current_user.username)
    return IResponseBase(data = row, message = "Telegram topic updated")


@router.post(
    "/telegram/topics/{event_key}/test"
    , response_model = IResponseBase[dict]
    , summary        = "Send a test message to a Telegram Supergroup topic"
)
def test_telegram_topic(
    event_key      : str
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    res = TelegramAuthService.test_topic(session, event_key, current_user.username)
    return IResponseBase(data = res, message = "Test message sent to Telegram topic")
