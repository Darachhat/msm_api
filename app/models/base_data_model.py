from typing import List, Optional
import uuid

from sqlalchemy                     import BigInteger, Boolean, ForeignKey, Integer, SmallInteger, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm                 import Mapped, mapped_column, relationship

from app.models.base_model import Base


class TRANSLATE_MODEL(Base):
    __tablename__  = "translate"
    __table_args__ = {"schema": "base_data"}

    id          : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ref_id      : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), nullable=False)
    schema_name : Mapped[str]           = mapped_column(String(100), nullable=False)
    table_name  : Mapped[str]           = mapped_column(String(100), nullable=False)
    column_name : Mapped[str]           = mapped_column(String(100), nullable=False)
    en          : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    km          : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cn          : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    jp          : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    kr          : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note        : Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class STATUS_MODEL(Base):
    __tablename__  = "status"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID]           = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]                 = mapped_column(String(100), nullable=False, unique=True)
    name         : Mapped[str]                 = mapped_column(String(255), nullable=False)
    translate_id : Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True)
        , ForeignKey("base_data.translate.id")
        , nullable = True
    )

    translate : Mapped[Optional["TRANSLATE_MODEL"]] = relationship("TRANSLATE_MODEL", foreign_keys=[translate_id])


class ROLE_MODEL(Base):
    """base_data.role — Role definitions (ADMIN, PHARMACIST, NURSE, VIEWER)."""

    __tablename__  = "role"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID]           = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]                 = mapped_column(String(50), nullable=False, unique=True)
    name         : Mapped[str]                 = mapped_column(String(150), nullable=False)
    description  : Mapped[Optional[str]]       = mapped_column(Text, nullable=True)
    translate_id : Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True)
        , ForeignKey("base_data.translate.id")
        , nullable = True
    )


class SERVICE_MODULE_MODEL(Base):
    """base_data.service_module — Controllable services/modules for RBAC (DASHBOARD, PATIENT, STOCK, etc.)."""

    __tablename__  = "service_module"
    __table_args__ = {"schema": "base_data"}

    id          : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code        : Mapped[str]           = mapped_column(String(50), nullable=False, unique=True)
    name        : Mapped[str]           = mapped_column(String(150), nullable=False)
    description : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sort_order  : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=0)


class ROLE_PERMISSION_MODEL(Base):
    """base_data.role_permission — Per-role, per-service Read/Write/Update/Delete flags."""

    __tablename__  = "role_permission"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    role_code    : Mapped[str]       = mapped_column(
        String(50)
        , ForeignKey("base_data.role.code", ondelete="CASCADE")
        , nullable = False
    )
    service_code : Mapped[str]       = mapped_column(
        String(50)
        , ForeignKey("base_data.service_module.code", ondelete="CASCADE")
        , nullable = False
    )
    can_read     : Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    can_write    : Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    can_update   : Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    can_delete   : Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)

    service : Mapped[Optional["SERVICE_MODULE_MODEL"]] = relationship(
        "SERVICE_MODULE_MODEL"
        , foreign_keys = [service_code]
    )


class DEPARTMENT_MODEL(Base):
    """base_data.department — Hospital department (e.g., SURGICAL_ICU)."""

    __tablename__  = "department"
    __table_args__ = {"schema": "base_data"}

    id               : Mapped[uuid.UUID]           = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code             : Mapped[str]                 = mapped_column(String(50), nullable=False, unique=True)
    name             : Mapped[str]                 = mapped_column(String(255), nullable=False)
    name_kh          : Mapped[str]                 = mapped_column(String(255), nullable=False)
    hospital_name    : Mapped[Optional[str]]       = mapped_column(String(255), nullable=True)
    hospital_name_kh : Mapped[Optional[str]]       = mapped_column(String(255), nullable=True)
    doc_number       : Mapped[Optional[str]]       = mapped_column(String(50), nullable=True)
    translate_id     : Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True)
        , ForeignKey("base_data.translate.id")
        , nullable = True
    )

    translate : Mapped[Optional["TRANSLATE_MODEL"]] = relationship("TRANSLATE_MODEL", foreign_keys=[translate_id])


class MEDICINE_CATEGORY_MODEL(Base):
    """base_data.medicine_category — the medicine type / tab (TABLET, INJECTION, NARCOTIC, ...)."""

    __tablename__  = "medicine_category"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID]           = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]                 = mapped_column(String(50), nullable=False, unique=True)
    name         : Mapped[str]                 = mapped_column(String(150), nullable=False)
    name_kh      : Mapped[str]                 = mapped_column(String(150), nullable=False)
    record_order : Mapped[int]                 = mapped_column(SmallInteger, nullable=False, default=0)
    color             : Mapped[Optional[str]]  = mapped_column(String(20), nullable=True)
    is_narcotic       : Mapped[bool]           = mapped_column(Boolean, nullable=False, default=False)
    requires_doctor   : Mapped[bool]           = mapped_column(Boolean, nullable=False, default=False)
    default_form_code : Mapped[Optional[str]]  = mapped_column(
        String(50)
        , ForeignKey("base_data.medicine_form.code")
        , nullable = True
    )
    is_system         : Mapped[bool]           = mapped_column(Boolean, nullable=False, default=False)
    translate_id : Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True)
        , ForeignKey("base_data.translate.id")
        , nullable = True
    )


class MEDICINE_FORM_MODEL(Base):
    """base_data.medicine_form — គ្រាប់ / Amp / FL / Solution / Gel / Aerosol."""

    __tablename__  = "medicine_form"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]           = mapped_column(String(50), nullable=False, unique=True)
    name         : Mapped[str]           = mapped_column(String(100), nullable=False)
    name_kh      : Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    unit_label   : Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    record_order : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=0)
    is_system    : Mapped[bool]          = mapped_column(Boolean, nullable=False, default=False)


class MEDICINE_MODEL(Base):
    """base_data.medicine — Master medicine catalog (146+ items across tablets, injections, narcotics)."""

    __tablename__  = "medicine"
    __table_args__ = {"schema": "base_data"}

    id              : Mapped[uuid.UUID]           = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code            : Mapped[str]                 = mapped_column(String(100), nullable=False, unique=True)
    name            : Mapped[str]                 = mapped_column(String(255), nullable=False)
    category_code   : Mapped[str]                 = mapped_column(
        String(50)
        , ForeignKey("base_data.medicine_category.code")
        , nullable = False
    )
    form_code       : Mapped[str]                 = mapped_column(
        String(50)
        , ForeignKey("base_data.medicine_form.code")
        , nullable = False
    )
    dosage          : Mapped[Optional[str]]       = mapped_column(String(100), nullable=True)
    unit_label      : Mapped[Optional[str]]       = mapped_column(String(50), nullable=True)
    is_narcotic     : Mapped[bool]                = mapped_column(Boolean, nullable=False, default=False)
    narcotic_doc_no : Mapped[Optional[str]]       = mapped_column(String(50), nullable=True)
    sort_order      : Mapped[int]                 = mapped_column(Integer, nullable=False, default=0)
    min_stock       : Mapped[int]                 = mapped_column(Integer, nullable=False, default=0)
    note            : Mapped[Optional[str]]       = mapped_column(Text, nullable=True)
    translate_id    : Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True)
        , ForeignKey("base_data.translate.id")
        , nullable = True
    )

    category : Mapped[Optional["MEDICINE_CATEGORY_MODEL"]] = relationship(
        "MEDICINE_CATEGORY_MODEL"
        , foreign_keys = [category_code]
    )
    form     : Mapped[Optional["MEDICINE_FORM_MODEL"]]     = relationship(
        "MEDICINE_FORM_MODEL"
        , foreign_keys = [form_code]
    )


class REPORT_TYPE_MODEL(Base):
    """base_data.report_type — Supported Excel report templates."""

    __tablename__  = "report_type"
    __table_args__ = {"schema": "base_data"}

    id          : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code        : Mapped[str]           = mapped_column(String(50), nullable=False, unique=True)
    name        : Mapped[str]           = mapped_column(String(255), nullable=False)
    name_kh        : Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    description    : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    day_start_time : Mapped[str]           = mapped_column(String(5), nullable=False, default="00:00")
    record_order   : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=0)
    allow_print      : Mapped[bool]                = mapped_column(Boolean, nullable=False, default=True)
    allow_excel      : Mapped[bool]                = mapped_column(Boolean, nullable=False, default=True)
    category_options : Mapped[Optional[List[str]]] = mapped_column(JSONB, nullable=True)


class DISCHARGE_TYPE_MODEL(Base):
    """base_data.discharge_type — Patient discharge types (ស្លាប់, បញ្ជូន, សុំចេញ)."""

    __tablename__  = "discharge_type"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]       = mapped_column(String(50), nullable=False, unique=True)
    name         : Mapped[str]       = mapped_column(String(150), nullable=False)
    name_kh      : Mapped[str]       = mapped_column(String(150), nullable=False)
    record_order : Mapped[int]       = mapped_column(SmallInteger, nullable=False, default=0)


class SHIFT_MODEL(Base):
    """base_data.shift — Work shifts for dispensing (DAY / NIGHT)."""

    __tablename__  = "shift"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]           = mapped_column(String(20), nullable=False, unique=True)
    name         : Mapped[str]           = mapped_column(String(100), nullable=False)
    name_kh      : Mapped[str]           = mapped_column(String(100), nullable=False)
    start_time   : Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    end_time     : Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    record_order : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=0)


class PAYMENT_METHOD_MODEL(Base):
    """base_data.payment_method — Payment methods for dispensing (CASH / NSSF / HEF / CREDIT / VULNERABLE)."""

    __tablename__  = "payment_method"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]           = mapped_column(String(20), nullable=False, unique=True)
    name         : Mapped[str]           = mapped_column(String(100), nullable=False)
    name_kh      : Mapped[str]           = mapped_column(String(100), nullable=False)
    hint         : Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    hint_kh      : Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    badge_color  : Mapped[str]           = mapped_column(String(20), nullable=False, default="slate")
    record_order : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=0)


class DOCTOR_MODEL(Base):
    """base_data.doctor — Department doctors list."""

    __tablename__  = "doctor"
    __table_args__ = {"schema": "base_data"}

    id           : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code         : Mapped[str]           = mapped_column(String(50), nullable=False, unique=True)
    name         : Mapped[str]           = mapped_column(String(255), nullable=False)
    name_kh      : Mapped[str]           = mapped_column(String(255), nullable=False)
    sex          : Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    record_order : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=0)


class APP_SETTING_MODEL(Base):
    """base_data.app_setting — System-wide key-value settings (e.g., idle_timeout_minutes)."""

    __tablename__  = "app_setting"
    __table_args__ = {"schema": "base_data"}

    id          : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key         : Mapped[str]           = mapped_column(String(100), nullable=False, unique=True)
    value       : Mapped[str]           = mapped_column(String(500), nullable=False)
    description : Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class STORAGE_ACCOUNT_MODEL(Base):
    """base_data.storage_account — Multi-account Cloudflare R2 object storage credentials."""

    __tablename__  = "storage_account"
    __table_args__ = {"schema": "base_data"}

    id                       : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code                     : Mapped[str]           = mapped_column(String(50), nullable=False, unique=True)
    name                     : Mapped[str]           = mapped_column(String(150), nullable=False)
    provider                 : Mapped[str]           = mapped_column(String(50), nullable=False, default="CLOUDFLARE_R2")
    account_id               : Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    endpoint_url             : Mapped[str]           = mapped_column(String(500), nullable=False)
    bucket_name              : Mapped[str]           = mapped_column(String(150), nullable=False, default="medicine-stock-reports")
    access_key_id            : Mapped[str]           = mapped_column(String(255), nullable=False)
    secret_access_key_enc    : Mapped[str]           = mapped_column(Text, nullable=False)
    region                   : Mapped[str]           = mapped_column(String(50), nullable=False, default="auto")
    presigned_expire_seconds : Mapped[int]           = mapped_column(Integer, nullable=False, default=3600)
    is_default               : Mapped[bool]          = mapped_column(Boolean, nullable=False, default=False)
    note                     : Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class SYSTEM_ASSET_MODEL(Base):
    """base_data.system_asset — Configurable system branding & user guide images backed by R2."""

    __tablename__  = "system_asset"
    __table_args__ = {"schema": "base_data"}

    id             : Mapped[uuid.UUID]           = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code           : Mapped[str]                 = mapped_column(String(60), nullable=False, unique=True)
    name           : Mapped[str]                 = mapped_column(String(150), nullable=False)
    name_kh        : Mapped[Optional[str]]       = mapped_column(String(150), nullable=True)
    category       : Mapped[str]                 = mapped_column(String(30), nullable=False, default="BRANDING")
    file_object_id : Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True)
        , ForeignKey("data.file_object.id", ondelete="SET NULL")
        , nullable = True
    )
    default_url    : Mapped[str]                 = mapped_column(String(255), nullable=False)
    record_order   : Mapped[int]                 = mapped_column(SmallInteger, nullable=False, default=0)


class RESPONSE_MESSAGE_MODEL(Base):
    """base_data.response_message — DB-managed response codes and Khmer/English translations."""

    __tablename__  = "response_message"
    __table_args__ = {"schema": "base_data"}

    id            : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code          : Mapped[str]           = mapped_column(String(80), nullable=False, unique=True)
    http_status   : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=200)
    level         : Mapped[str]           = mapped_column(String(20), nullable=False, default="info")
    message_km    : Mapped[str]           = mapped_column(Text, nullable=False)
    message_en    : Mapped[str]           = mapped_column(Text, nullable=False)
    match_pattern : Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    description   : Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class UI_STYLE_MODEL(Base):
    """base_data.ui_style — DB-managed UI color & sidebar themes."""

    __tablename__  = "ui_style"
    __table_args__ = {"schema": "base_data"}

    id            : Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code          : Mapped[str]       = mapped_column(String(50), nullable=False, unique=True)
    name_km       : Mapped[str]       = mapped_column(String(120), nullable=False)
    name_en       : Mapped[str]       = mapped_column(String(120), nullable=False)
    sidebar_bg    : Mapped[str]       = mapped_column(String(255), nullable=False)
    light_sidebar : Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    page_bg       : Mapped[str]       = mapped_column(Text, nullable=False)
    primary_color : Mapped[str]       = mapped_column(String(30), nullable=False, default="#1D2971")
    primary_hover : Mapped[str]       = mapped_column(String(30), nullable=False, default="#1e40af")
    accent_color  : Mapped[str]       = mapped_column(String(30), nullable=False, default="#DDAD01")
    tint_color    : Mapped[str]       = mapped_column(String(30), nullable=False, default="#eff6ff")
    is_glass      : Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    record_order  : Mapped[int]       = mapped_column(SmallInteger, nullable=False, default=0)


class UI_FONT_MODEL(Base):
    """base_data.ui_font — DB-managed Khmer/Latin UI font catalog."""

    __tablename__  = "ui_font"
    __table_args__ = {"schema": "base_data"}

    id             : Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code           : Mapped[str]       = mapped_column(String(60), nullable=False, unique=True)
    name           : Mapped[str]       = mapped_column(String(120), nullable=False)
    desc_km        : Mapped[str]       = mapped_column(String(255), nullable=False, default="")
    desc_en        : Mapped[str]       = mapped_column(String(255), nullable=False, default="")
    css_family     : Mapped[str]       = mapped_column(String(255), nullable=False)
    is_recommended : Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    record_order   : Mapped[int]       = mapped_column(SmallInteger, nullable=False, default=0)


class TELEGRAM_CONFIG_MODEL(Base):
    """base_data.telegram_config — Encrypted Telegram Bot credentials, Supergroup chat_id, and feature toggles."""

    __tablename__  = "telegram_config"
    __table_args__ = {"schema": "base_data"}

    id                    : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code                  : Mapped[str]           = mapped_column(String(50), nullable=False, unique=True, default="DEFAULT")
    bot_username          : Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    bot_token_enc         : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    webhook_secret        : Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    supergroup_chat_id    : Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    supergroup_title      : Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    login_otp_enabled     : Mapped[bool]          = mapped_column(Boolean, nullable=False, default=True)
    login_sso_enabled     : Mapped[bool]          = mapped_column(Boolean, nullable=False, default=True)
    notifications_enabled : Mapped[bool]          = mapped_column(Boolean, nullable=False, default=True)
    otp_expire_seconds    : Mapped[int]           = mapped_column(Integer, nullable=False, default=300)
    oidc_client_id        : Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    oidc_client_secret_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    default_template      : Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class TELEGRAM_TOPIC_MODEL(Base):
    """base_data.telegram_topic — Supergroup forum topic routing per event_key."""

    __tablename__  = "telegram_topic"
    __table_args__ = {"schema": "base_data"}

    id               : Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_key        : Mapped[str]           = mapped_column(String(50), nullable=False, unique=True)
    name_km          : Mapped[str]           = mapped_column(String(150), nullable=False)
    name_en          : Mapped[str]           = mapped_column(String(150), nullable=False)
    description_km   : Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    description_en   : Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    thread_id        : Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    is_enabled       : Mapped[bool]          = mapped_column(Boolean, nullable=False, default=True)
    message_template : Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    record_order     : Mapped[int]           = mapped_column(SmallInteger, nullable=False, default=0)
