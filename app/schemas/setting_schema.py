from datetime import datetime
from typing   import List, Optional
from uuid     import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class ServiceModuleResponse(BaseModel):
    id          : UUID
    code        : str
    name        : str
    description : Optional[str] = None
    sort_order  : int

    model_config = ConfigDict(from_attributes = True)


class RolePermissionInput(BaseModel):
    service_code : str
    can_read     : bool = False
    can_write    : bool = False
    can_update   : bool = False
    can_delete   : bool = False


class RolePermissionResponse(BaseModel):
    id           : UUID
    role_code    : str
    service_code : str
    can_read     : bool
    can_write    : bool
    can_update   : bool
    can_delete   : bool

    model_config = ConfigDict(from_attributes = True)


class RoleCreate(BaseModel):
    code        : Optional[str]             = Field(None, min_length = 2, max_length = 50)
    name        : str                       = Field(..., min_length = 1, max_length = 150)
    description : Optional[str]             = None
    permissions : List[RolePermissionInput] = []


class RoleUpdate(BaseModel):
    name        : Optional[str]                       = Field(None, min_length = 1, max_length = 150)
    description : Optional[str]                       = None
    permissions : Optional[List[RolePermissionInput]] = None


class RoleResponse(BaseModel):
    id          : UUID
    code        : str
    name        : str
    description : Optional[str]                = None
    status_code : str
    user_count  : int                          = 0
    permissions : List[RolePermissionResponse] = []

    model_config = ConfigDict(from_attributes = True)


class UserCreateByAdmin(BaseModel):
    username        : str                = Field(..., min_length = 3, max_length = 100)
    email           : Optional[EmailStr] = None
    phone_number    : Optional[str]      = Field(None, max_length = 30)
    full_name       : str                = Field(..., min_length = 1, max_length = 255)
    full_name_kh    : Optional[str]      = None
    password        : str                = Field(..., min_length = 8, max_length = 128)
    role_code       : str                = "PHARMACIST"
    department_code : Optional[str]      = "SURGICAL_ICU"


class UserUpdateByAdmin(BaseModel):
    email           : Optional[EmailStr] = None
    phone_number    : Optional[str]      = Field(None, max_length = 30)
    full_name       : Optional[str]      = None
    full_name_kh    : Optional[str]      = None
    password        : Optional[str]      = Field(None, min_length = 8, max_length = 128)
    role_code       : Optional[str]      = None
    department_code : Optional[str]      = None
    is_active       : Optional[bool]     = None
    status_code     : Optional[str]      = None


class LoginHistoryResponse(BaseModel):
    id             : UUID
    user_id        : Optional[UUID] = None
    username       : str
    ip_address     : Optional[str]  = None
    user_agent     : Optional[str]  = None
    login_status   : str
    failure_reason : Optional[str]  = None
    login_datetime : datetime

    model_config = ConfigDict(from_attributes = True)


class ReportTypeResponse(BaseModel):
    id               : UUID
    code             : str
    name             : str
    name_kh          : Optional[str]       = None
    description      : Optional[str]       = None
    day_start_time   : str                 = "00:00"
    record_order     : int                 = 0
    allow_print      : bool                = True
    allow_excel      : bool                = True
    category_options : Optional[List[str]] = None

    model_config = ConfigDict(from_attributes = True)


class ReportTypeUpdate(BaseModel):
    day_start_time   : Optional[str]       = Field(None, pattern = r"^([01]\d|2[0-3]):[0-5]\d$")
    allow_print      : Optional[bool]      = None
    allow_excel      : Optional[bool]      = None
    category_options : Optional[List[str]] = None


class ShiftSettingResponse(BaseModel):
    id           : UUID
    code         : str
    name         : str
    name_kh      : str
    start_time   : Optional[str] = None
    end_time     : Optional[str] = None
    record_order : int           = 0
    status_code  : str           = "ACTIVE"
    usage_count  : int           = 0

    model_config = ConfigDict(from_attributes = True)


class ShiftCreate(BaseModel):
    code         : str           = Field(..., min_length = 1, max_length = 20, pattern = r"^[A-Za-z0-9_]+$")
    name         : str           = Field(..., min_length = 1, max_length = 100)
    name_kh      : str           = Field(..., min_length = 1, max_length = 100)
    start_time   : Optional[str] = Field(None, pattern = r"^([01]\d|2[0-3]):[0-5]\d$")
    end_time     : Optional[str] = Field(None, pattern = r"^([01]\d|2[0-3]):[0-5]\d$")
    record_order : int           = Field(0, ge = 0, le = 999)
    status_code  : str           = Field("ACTIVE")


class ShiftUpdate(BaseModel):
    name         : Optional[str] = Field(None, min_length = 1, max_length = 100)
    name_kh      : Optional[str] = Field(None, min_length = 1, max_length = 100)
    start_time   : Optional[str] = Field(None, pattern = r"^([01]\d|2[0-3]):[0-5]\d$")
    end_time     : Optional[str] = Field(None, pattern = r"^([01]\d|2[0-3]):[0-5]\d$")
    record_order : Optional[int] = Field(None, ge = 0, le = 999)
    status_code  : Optional[str] = None


class PaymentMethodSettingResponse(BaseModel):
    id           : UUID
    code         : str
    name         : str
    name_kh      : str
    hint         : Optional[str] = None
    hint_kh      : Optional[str] = None
    badge_color  : str           = "slate"
    record_order : int           = 0
    status_code  : str           = "ACTIVE"
    usage_count  : int           = 0

    model_config = ConfigDict(from_attributes = True)


class PaymentMethodCreate(BaseModel):
    code         : str           = Field(..., min_length = 1, max_length = 20, pattern = r"^[A-Za-z0-9_]+$")
    name         : str           = Field(..., min_length = 1, max_length = 100)
    name_kh      : str           = Field(..., min_length = 1, max_length = 100)
    hint         : Optional[str] = Field(None, max_length = 150)
    hint_kh      : Optional[str] = Field(None, max_length = 150)
    badge_color  : str           = Field("slate", pattern = r"^(green|blue|amber|red|violet|slate)$")
    record_order : int           = Field(0, ge = 0, le = 999)
    status_code  : str           = Field("ACTIVE")


class PaymentMethodUpdate(BaseModel):
    name         : Optional[str] = Field(None, min_length = 1, max_length = 100)
    name_kh      : Optional[str] = Field(None, min_length = 1, max_length = 100)
    hint         : Optional[str] = Field(None, max_length = 150)
    hint_kh      : Optional[str] = Field(None, max_length = 150)
    badge_color  : Optional[str] = Field(None, pattern = r"^(green|blue|amber|red|violet|slate)$")
    record_order : Optional[int] = Field(None, ge = 0, le = 999)
    status_code  : Optional[str] = None


class DoctorSettingResponse(BaseModel):
    id           : UUID
    code         : str
    name         : str
    name_kh      : str
    sex          : Optional[str] = None
    record_order : int           = 0
    status_code  : str           = "ACTIVE"

    model_config = ConfigDict(from_attributes = True)


class DoctorCreate(BaseModel):
    code         : str           = Field(..., min_length = 1, max_length = 50, pattern = r"^[A-Za-z0-9_]+$")
    name         : str           = Field(..., min_length = 1, max_length = 255)
    name_kh      : str           = Field(..., min_length = 1, max_length = 255)
    sex          : Optional[str] = Field(None, pattern = r"^(M|F)$")
    record_order : int           = Field(0, ge = 0, le = 999)
    status_code  : str           = Field("ACTIVE")


class DoctorUpdate(BaseModel):
    name         : Optional[str] = Field(None, min_length = 1, max_length = 255)
    name_kh      : Optional[str] = Field(None, min_length = 1, max_length = 255)
    sex          : Optional[str] = Field(None, pattern = r"^(M|F)$")
    record_order : Optional[int] = Field(None, ge = 0, le = 999)
    status_code  : Optional[str] = None


class AppSettingResponse(BaseModel):
    idle_timeout_minutes : int = Field(2, ge = 0, le = 1440)
    default_lang         : str = Field("km")
    default_theme        : str = Field("light")
    default_style        : str = Field("white")
    default_font_size    : str = Field("md")
    default_font_family  : str = Field("kantumruy-pro")
    default_menu_type       : str  = Field("expanded")
    default_table_layout    : str  = Field("classic")
    auto_assign_daily_usage : bool = Field(True)


class AppSettingUpdate(BaseModel):
    idle_timeout_minutes : Optional[int] = Field(None, ge = 0, le = 1440)
    default_lang         : Optional[str] = Field(None, pattern = r"^(km|en)$")
    default_theme        : Optional[str] = Field(None, pattern = r"^(light|system|dark)$")
    default_style        : Optional[str] = Field(None, pattern = r"^[a-z0-9][a-z0-9_-]{0,49}$")
    default_font_size    : Optional[str] = Field(None, pattern = r"^(xs|sm|md|lg)$")
    default_font_family  : Optional[str] = Field(None, pattern = r"^[a-z0-9][a-z0-9_-]{0,59}$")
    default_menu_type       : Optional[str]  = Field(None, pattern = r"^(compact|expanded|top)$")
    default_table_layout    : Optional[str]  = Field(None, pattern = r"^(classic|compact)$")
    auto_assign_daily_usage : Optional[bool] = None


class StorageAccountResponse(BaseModel):
    id                       : UUID
    code                     : str
    name                     : str
    provider                 : str           = "CLOUDFLARE_R2"
    account_id               : Optional[str] = None
    endpoint_url             : str
    bucket_name              : str
    access_key_id            : str
    secret_key_masked        : str           = ""
    region                   : str           = "auto"
    presigned_expire_seconds : int           = 3600
    is_default               : bool          = False
    note                     : Optional[str] = None
    status_code              : str           = "ACTIVE"
    file_count               : int           = 0

    model_config = ConfigDict(from_attributes = True)


class StorageAccountCreate(BaseModel):
    code                     : Optional[str] = Field(None, min_length = 2, max_length = 50, pattern = r"^[A-Za-z0-9_-]+$")
    name                     : str           = Field(..., min_length = 1, max_length = 150)
    account_id               : Optional[str] = Field(None, max_length = 120)
    endpoint_url             : Optional[str] = Field(None, max_length = 500)
    bucket_name              : str           = Field("medicine-stock-reports", min_length = 1, max_length = 150)
    access_key_id            : str           = Field(..., min_length = 1, max_length = 255)
    secret_access_key        : str           = Field(..., min_length = 1, max_length = 500)
    region                   : str           = Field("auto", max_length = 50)
    presigned_expire_seconds : int           = Field(3600, ge = 60, le = 604800)
    is_default               : bool          = False
    note                     : Optional[str] = None


class StorageAccountUpdate(BaseModel):
    name                     : Optional[str]  = Field(None, min_length = 1, max_length = 150)
    account_id               : Optional[str]  = Field(None, max_length = 120)
    endpoint_url             : Optional[str]  = Field(None, max_length = 500)
    bucket_name              : Optional[str]  = Field(None, min_length = 1, max_length = 150)
    access_key_id            : Optional[str]  = Field(None, min_length = 1, max_length = 255)
    secret_access_key        : Optional[str]  = Field(None, max_length = 500)
    region                   : Optional[str]  = Field(None, max_length = 50)
    presigned_expire_seconds : Optional[int]  = Field(None, ge = 60, le = 604800)
    is_default               : Optional[bool] = None
    note                     : Optional[str]  = None
    status_code              : Optional[str]  = None


class StorageAccountTestResult(BaseModel):
    ok      : bool
    message : str


class SystemAssetResponse(BaseModel):
    id               : UUID
    code             : str
    name             : str
    name_kh          : Optional[str]      = None
    category         : str                = "BRANDING"
    url              : str
    default_url      : str
    is_custom        : bool               = False
    file_size        : Optional[int]      = None
    mime_type        : Optional[str]      = None
    record_order     : int                = 0
    updated_datetime : Optional[datetime] = None

    model_config = ConfigDict(from_attributes = True)


class PublicAssetItem(BaseModel):
    code        : str
    url         : str
    default_url : str
    is_custom   : bool = False


class ResponseMessageResponse(BaseModel):
    id            : UUID
    code          : str
    http_status   : int           = 200
    level         : str           = "info"
    message_km    : str
    message_en    : str
    match_pattern : Optional[str] = None
    description   : Optional[str] = None
    status_code   : str           = "ACTIVE"

    model_config = ConfigDict(from_attributes = True)


class ResponseMessageCreate(BaseModel):
    code          : str           = Field(..., min_length = 2, max_length = 80, pattern = r"^[A-Z0-9_]+$")
    http_status   : int           = Field(400, ge = 100, le = 599)
    level         : str           = Field("error", pattern = r"^(success|error|warning|info)$")
    message_km    : str           = Field(..., min_length = 1)
    message_en    : str           = Field(..., min_length = 1)
    match_pattern : Optional[str] = Field(None, max_length = 255)
    description   : Optional[str] = None


class ResponseMessageUpdate(BaseModel):
    http_status   : Optional[int] = Field(None, ge = 100, le = 599)
    level         : Optional[str] = Field(None, pattern = r"^(success|error|warning|info)$")
    message_km    : Optional[str] = Field(None, min_length = 1)
    message_en    : Optional[str] = Field(None, min_length = 1)
    match_pattern : Optional[str] = Field(None, max_length = 255)
    description   : Optional[str] = None
    status_code   : Optional[str] = None


class UIStyleResponse(BaseModel):
    id            : Optional[UUID] = None
    code          : str
    name_km       : str
    name_en       : str
    sidebar_bg    : str
    light_sidebar : bool           = False
    page_bg       : str
    primary_color : str            = "#1D2971"
    primary_hover : str            = "#1e40af"
    accent_color  : str            = "#DDAD01"
    tint_color    : str            = "#eff6ff"
    is_glass      : bool           = False
    record_order  : int            = 0
    status_code   : str            = "ACTIVE"

    model_config = ConfigDict(from_attributes = True)


class UIStyleCreate(BaseModel):
    code          : str  = Field(..., min_length = 2, max_length = 50, pattern = r"^[a-z0-9][a-z0-9_-]{1,49}$")
    name_km       : str  = Field(..., min_length = 1, max_length = 120)
    name_en       : str  = Field(..., min_length = 1, max_length = 120)
    sidebar_bg    : str  = Field(..., min_length = 1, max_length = 255)
    light_sidebar : bool = False
    page_bg       : str  = Field(..., min_length = 1)
    primary_color : str  = Field("#1D2971", min_length = 3, max_length = 30)
    primary_hover : str  = Field("#1e40af", min_length = 3, max_length = 30)
    accent_color  : str  = Field("#DDAD01", min_length = 3, max_length = 30)
    tint_color    : str  = Field("#eff6ff", min_length = 3, max_length = 30)
    is_glass      : bool = False
    record_order  : int  = Field(0, ge = 0, le = 999)


class UIStyleUpdate(BaseModel):
    name_km       : Optional[str]  = Field(None, min_length = 1, max_length = 120)
    name_en       : Optional[str]  = Field(None, min_length = 1, max_length = 120)
    sidebar_bg    : Optional[str]  = Field(None, min_length = 1, max_length = 255)
    light_sidebar : Optional[bool] = None
    page_bg       : Optional[str]  = Field(None, min_length = 1)
    primary_color : Optional[str]  = Field(None, min_length = 3, max_length = 30)
    primary_hover : Optional[str]  = Field(None, min_length = 3, max_length = 30)
    accent_color  : Optional[str]  = Field(None, min_length = 3, max_length = 30)
    tint_color    : Optional[str]  = Field(None, min_length = 3, max_length = 30)
    is_glass      : Optional[bool] = None
    record_order  : Optional[int]  = Field(None, ge = 0, le = 999)
    status_code   : Optional[str]  = None


class UIFontResponse(BaseModel):
    id             : Optional[UUID] = None
    code           : str
    name           : str
    desc_km        : str            = ""
    desc_en        : str            = ""
    css_family     : str
    is_recommended : bool           = False
    record_order   : int            = 0
    status_code    : str            = "ACTIVE"

    model_config = ConfigDict(from_attributes = True)


class UIFontCreate(BaseModel):
    code           : str  = Field(..., min_length = 2, max_length = 60, pattern = r"^[a-z0-9][a-z0-9_-]{1,59}$")
    name           : str  = Field(..., min_length = 1, max_length = 120)
    desc_km        : str  = Field("", max_length = 255)
    desc_en        : str  = Field("", max_length = 255)
    css_family     : str  = Field(..., min_length = 1, max_length = 255)
    is_recommended : bool = False
    record_order   : int  = Field(0, ge = 0, le = 999)


class UIFontUpdate(BaseModel):
    name           : Optional[str]  = Field(None, min_length = 1, max_length = 120)
    desc_km        : Optional[str]  = Field(None, max_length = 255)
    desc_en        : Optional[str]  = Field(None, max_length = 255)
    css_family     : Optional[str]  = Field(None, min_length = 1, max_length = 255)
    is_recommended : Optional[bool] = None
    record_order   : Optional[int]  = Field(None, ge = 0, le = 999)
    status_code    : Optional[str]  = None


class UIConfigResponse(BaseModel):
    defaults : AppSettingResponse
    styles   : List[UIStyleResponse]
    fonts    : List[UIFontResponse]


class TelegramConfigUpdate(BaseModel):
    enabled               : Optional[bool] = None
    login_otp_enabled     : Optional[bool] = None
    login_sso_enabled     : Optional[bool] = None
    notifications_enabled : Optional[bool] = None
    bot_token             : Optional[str]  = Field(None, max_length = 200)
    oidc_client_id        : Optional[str]  = Field(None, max_length = 100)
    oidc_client_secret    : Optional[str]  = Field(None, max_length = 255)
    supergroup_chat_id    : Optional[int]  = None
    supergroup_title      : Optional[str]  = Field(None, max_length = 255)
    otp_expire_seconds    : Optional[int]  = Field(None, ge = 60, le = 1800)
    default_template      : Optional[str]  = Field(None, max_length = 3000)


class TelegramTopicUpdate(BaseModel):
    thread_id        : Optional[int]  = None
    is_enabled       : Optional[bool] = None
    name_km          : Optional[str]  = Field(None, min_length = 1, max_length = 150)
    name_en          : Optional[str]  = Field(None, min_length = 1, max_length = 150)
    message_template : Optional[str]  = Field(None, max_length = 3000)
