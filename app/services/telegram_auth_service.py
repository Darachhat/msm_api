import base64
from datetime import datetime, timedelta, timezone
import hashlib
import html
import hmac
import json
import re
import secrets
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode
from uuid   import UUID

from fastapi        import HTTPException, status
import httpx
import jwt
from jwt            import PyJWKClient
from sqlalchemy.orm import Session

from app.core.config                import settings
from app.core.constants             import utc_now_naive
from app.core.enum                  import STATUS_CODE_ENUM
from app.core.log                   import logger
from app.core.rate_limiter          import login_rate_limiter
from app.core.security              import decrypt_secret, encrypt_secret, hash_token, mask_secret
from app.models.base_data_model     import TELEGRAM_CONFIG_MODEL, TELEGRAM_TOPIC_MODEL
from app.models.data_model          import AUTH_OTP_MODEL, USER_MODEL
from app.schemas.auth_schema        import AccessTokenResponse
from app.services.auth_service      import AuthService
from app.services.telegram_messenger import DEFAULT_PRE_TEMPLATE, TelegramMessenger, render_pre_card

TELEGRAM_API_BASE   = "https://api.telegram.org"
TELEGRAM_OIDC_ISS   = "https://oauth.telegram.org"
TELEGRAM_OIDC_AUTH  = f"{TELEGRAM_OIDC_ISS}/auth"
TELEGRAM_OIDC_TOKEN = f"{TELEGRAM_OIDC_ISS}/token"
TELEGRAM_OIDC_JWKS  = f"{TELEGRAM_OIDC_ISS}/.well-known/jwks.json"
OTP_MAX_ATTEMPTS    = 5

_OIDC_JWK_CLIENT = PyJWKClient(TELEGRAM_OIDC_JWKS, cache_keys = True, lifespan = 3600)


def normalize_phone(raw: Optional[str]) -> Optional[str]:
    """Normalize phone number into E.164 (defaults Cambodian local 0XX... -> +855XX...)."""
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-().]+", "", raw.strip())
    if not cleaned:
        return None
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if cleaned.startswith("+"):
        digits = re.sub(r"\D", "", cleaned[1:])
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    digits = re.sub(r"\D", "", cleaned)
    if digits.startswith("0") and 8 <= len(digits) <= 10:
        return f"+855{digits[1:]}"
    if digits.startswith("855") and 10 <= len(digits) <= 12:
        return f"+{digits}"
    if 8 <= len(digits) <= 15:
        return f"+{digits}"
    return None


def mask_phone(phone: str) -> str:
    if len(phone) <= 6:
        return phone
    return f"{phone[:5]}***{phone[-3:]}"


class TelegramAuthService:
    """Free Telegram Bot OTP login, contact linking, and Supergroup topic notifications."""

    @staticmethod
    def _get_or_create_config(session: Session, actor: str = "SYSTEM", create: bool = False) -> Optional[TELEGRAM_CONFIG_MODEL]:
        try:
            row = (
                session.query(TELEGRAM_CONFIG_MODEL)
                .filter(
                    TELEGRAM_CONFIG_MODEL.code == "DEFAULT"
                    , TELEGRAM_CONFIG_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
            if row or not create:
                return row
            row = TELEGRAM_CONFIG_MODEL(
                code                    = "DEFAULT"
                , bot_username          = "msm_ksfh_bot"
                , supergroup_title      = "KSFH & MSM Integration"
                , login_otp_enabled     = True
                , notifications_enabled = True
                , otp_expire_seconds    = 300
                , status_code           = STATUS_CODE_ENUM.ACTIVE.value
                , created_by            = actor
            )
            session.add(row)
            session.flush()
            return row
        except Exception:
            session.rollback()
            return None

    @classmethod
    def _get_bot_token(cls, session: Session) -> Optional[str]:
        cfg = cls._get_or_create_config(session, create = False)
        if not cfg or not cfg.bot_token_enc:
            return None
        try:
            return decrypt_secret(cfg.bot_token_enc)
        except Exception:
            return None

    @staticmethod
    def _tg_post(bot_token: str, method: str, payload: Optional[dict] = None) -> dict:
        url = f"{TELEGRAM_API_BASE}/bot{bot_token}/{method}"
        try:
            with httpx.Client(timeout = 12.0) as client:
                resp = client.post(url, json = payload or {})
            data = resp.json()
        except Exception as exc:
            logger.error("TelegramAuthService._tg_post failed", f"method: {method}", f"error: {exc}")
            raise HTTPException(
                status_code = status.HTTP_502_BAD_GATEWAY
                , detail    = f"Unable to reach Telegram API ({method})."
            )
        if not data.get("ok"):
            desc = data.get("description") or "Telegram API returned an error."
            logger.warn("TelegramAuthService._tg_post not ok", f"method: {method}", f"desc: {desc}")
            raise HTTPException(status_code = status.HTTP_502_BAD_GATEWAY, detail = desc)
        return data.get("result") or {}

    @staticmethod
    def list_topics(session: Session) -> List[dict]:
        try:
            rows = (
                session.query(TELEGRAM_TOPIC_MODEL)
                .filter(TELEGRAM_TOPIC_MODEL.deleted_datetime.is_(None))
                .order_by(TELEGRAM_TOPIC_MODEL.record_order.asc(), TELEGRAM_TOPIC_MODEL.created_datetime.asc())
                .all()
            )
            return [
                {
                    "id"                : str(r.id)
                    , "event_key"       : r.event_key
                    , "name_km"         : r.name_km
                    , "name_en"         : r.name_en
                    , "description_km"  : r.description_km or ""
                    , "description_en"  : r.description_en or ""
                    , "thread_id"       : r.thread_id
                    , "is_enabled"      : bool(r.is_enabled)
                    , "message_template": r.message_template or ""
                    , "record_order"    : r.record_order
                }
                for r in rows
            ]
        except Exception:
            session.rollback()
            return []

    @classmethod
    def _get_oidc_secret(cls, session: Session) -> Optional[str]:
        cfg = cls._get_or_create_config(session, create = False)
        if not cfg or not cfg.oidc_client_secret_enc:
            return None
        try:
            return decrypt_secret(cfg.oidc_client_secret_enc)
        except Exception:
            return None

    @staticmethod
    def _oidc_redirect_uri() -> str:
        base_url = (settings.APP_BASE_URL or "").rstrip("/")
        return f"{base_url}/auth/telegram/callback" if base_url else ""

    @classmethod
    def get_public_config(cls, session: Session) -> dict:
        cfg         = cls._get_or_create_config(session, create = False)
        has_token   = bool(cls._get_bot_token(session))
        has_oidc    = bool(cfg and (cfg.oidc_client_id or "").strip() and cls._get_oidc_secret(session))
        otp_enabled = bool(cfg and cfg.login_otp_enabled and has_token)
        sso_enabled = bool(cfg and cfg.login_sso_enabled and has_oidc)
        username    = (cfg.bot_username or "").strip() if cfg else ""
        return {
            "enabled"       : otp_enabled
            , "otp_enabled" : otp_enabled
            , "sso_enabled" : sso_enabled
            , "bot_username": username or None
            , "bot_url"     : f"https://t.me/{username}" if username else None
        }

    @classmethod
    def get_admin_config(cls, session: Session) -> dict:
        cfg         = cls._get_or_create_config(session, create = False)
        token       = cls._get_bot_token(session)
        oidc_secret = cls._get_oidc_secret(session)
        username    = (cfg.bot_username or "").strip() if cfg else ""
        base_url    = (settings.APP_BASE_URL or "").rstrip("/")
        webhook_url = f"{base_url}{settings.API_V1_STR}/auth/telegram/webhook" if base_url else ""
        return {
            "enabled"                  : bool(cfg.login_otp_enabled) if cfg else False
            , "login_otp_enabled"      : bool(cfg.login_otp_enabled) if cfg else False
            , "login_sso_enabled"      : bool(cfg.login_sso_enabled) if cfg else False
            , "notifications_enabled"  : bool(cfg.notifications_enabled) if cfg else False
            , "configured"             : bool(token)
            , "bot_token_masked"       : mask_secret(token) if token else ""
            , "oidc_configured"        : bool(cfg and (cfg.oidc_client_id or "").strip() and oidc_secret)
            , "oidc_client_id"         : (cfg.oidc_client_id or "") if cfg else ""
            , "oidc_client_secret_masked": mask_secret(oidc_secret) if oidc_secret else ""
            , "oidc_redirect_uri"      : cls._oidc_redirect_uri()
            , "bot_username"           : username
            , "bot_url"                : f"https://t.me/{username}" if username else ""
            , "supergroup_chat_id"     : cfg.supergroup_chat_id if cfg else None
            , "supergroup_title"       : (cfg.supergroup_title or "") if cfg else ""
            , "otp_expire_seconds"     : int(cfg.otp_expire_seconds or 300) if cfg else 300
            , "default_template"       : (cfg.default_template or "") if cfg else ""
            , "system_default_template": DEFAULT_PRE_TEMPLATE
            , "webhook_url"            : webhook_url
            , "topics"                 : cls.list_topics(session)
        }

    @classmethod
    def update_admin_config(
        cls
        , session               : Session
        , actor                 : str
        , login_otp_enabled     : Optional[bool] = None
        , login_sso_enabled     : Optional[bool] = None
        , notifications_enabled : Optional[bool] = None
        , bot_token             : Optional[str]  = None
        , oidc_client_id        : Optional[str]  = None
        , oidc_client_secret    : Optional[str]  = None
        , supergroup_chat_id    : Optional[int]  = None
        , supergroup_title      : Optional[str]  = None
        , otp_expire_seconds    : Optional[int]  = None
        , default_template      : Optional[str]  = None
    ) -> dict:
        cfg = cls._get_or_create_config(session, actor = actor, create = True)
        if not cfg:
            raise HTTPException(status_code = status.HTTP_500_INTERNAL_SERVER_ERROR, detail = "Telegram config table not initialized.")

        if login_otp_enabled is not None:
            cfg.login_otp_enabled = bool(login_otp_enabled)
        if login_sso_enabled is not None:
            cfg.login_sso_enabled = bool(login_sso_enabled)
        if notifications_enabled is not None:
            cfg.notifications_enabled = bool(notifications_enabled)
        if oidc_client_id is not None:
            cfg.oidc_client_id = oidc_client_id.strip() or None
        if oidc_client_secret is not None and oidc_client_secret.strip():
            cfg.oidc_client_secret_enc = encrypt_secret(oidc_client_secret.strip())
        if supergroup_chat_id is not None:
            cfg.supergroup_chat_id = supergroup_chat_id
        if supergroup_title is not None:
            cfg.supergroup_title = supergroup_title.strip() or None
        if otp_expire_seconds is not None and 60 <= otp_expire_seconds <= 1800:
            cfg.otp_expire_seconds = otp_expire_seconds
        if default_template is not None:
            cfg.default_template = default_template.strip() or None

        clean_token = (bot_token or "").strip()
        if clean_token:
            me = cls._tg_post(clean_token, "getMe")
            username = (me.get("username") or "").strip()
            cfg.bot_token_enc = encrypt_secret(clean_token)
            if username:
                cfg.bot_username = username

        cfg.updated_by       = actor
        cfg.updated_datetime = utc_now_naive()
        session.commit()
        return cls.get_admin_config(session)

    @classmethod
    def update_topic(
        cls
        , session    : Session
        , topic_id   : UUID
        , payload    : dict
        , actor      : str
    ) -> dict:
        row = (
            session.query(TELEGRAM_TOPIC_MODEL)
            .filter(TELEGRAM_TOPIC_MODEL.id == topic_id, TELEGRAM_TOPIC_MODEL.deleted_datetime.is_(None))
            .first()
        )
        if not row:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Telegram topic not found.")
        for field in ("thread_id", "is_enabled", "name_km", "name_en", "message_template"):
            if field in payload:
                val = payload[field]
                if isinstance(val, str):
                    val = val.strip()
                    if field == "message_template" and not val:
                        val = None
                setattr(row, field, val)
        row.updated_by       = actor
        row.updated_datetime = utc_now_naive()
        session.commit()
        session.refresh(row)
        return {
            "id"                : str(row.id)
            , "event_key"       : row.event_key
            , "name_km"         : row.name_km
            , "name_en"         : row.name_en
            , "description_km"  : row.description_km or ""
            , "description_en"  : row.description_en or ""
            , "thread_id"       : row.thread_id
            , "is_enabled"      : bool(row.is_enabled)
            , "message_template": row.message_template or ""
            , "record_order"    : row.record_order
        }

    @classmethod
    def setup_webhook(cls, session: Session, actor: str) -> dict:
        cfg   = cls._get_or_create_config(session, actor = actor, create = True)
        token = cls._get_bot_token(session)
        if not cfg or not token:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "Telegram Bot token is not configured.")

        me       = cls._tg_post(token, "getMe")
        username = (me.get("username") or "").strip()
        if username:
            cfg.bot_username = username
        if not cfg.webhook_secret:
            cfg.webhook_secret = secrets.token_urlsafe(32)

        base_url = (settings.APP_BASE_URL or "").rstrip("/")
        if not base_url:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "APP_BASE_URL is not configured.")
        webhook_url = f"{base_url}{settings.API_V1_STR}/auth/telegram/webhook"
        cls._tg_post(
            token
            , "setWebhook"
            , {
                "url"              : webhook_url
                , "secret_token"   : cfg.webhook_secret
                , "allowed_updates": ["message"]
            }
        )
        cfg.updated_by       = actor
        cfg.updated_datetime = utc_now_naive()
        session.commit()
        TelegramMessenger.notify(
            event_key  = "SYSTEM_ERRORS"
            , title    = "Telegram Webhook Registered"
            , level    = "SUCCESS"
            , actor    = actor
            , fields   = {
                "Bot"       : f"@{cfg.bot_username}"
                , "Webhook" : webhook_url
                , "By"      : f"@{actor}"
            }
        )
        return {
            "ok"            : True
            , "bot_username": cfg.bot_username or ""
            , "bot_url"     : f"https://t.me/{cfg.bot_username}" if cfg.bot_username else ""
            , "webhook_url" : webhook_url
        }

    @classmethod
    def send_topic_message(cls, session: Session, event_key: str, text: str, force_test: bool = False) -> bool:
        """Send an HTML message to a configured Supergroup topic. Safe no-op unless force_test=True."""
        cfg   = cls._get_or_create_config(session, create = False)
        token = cls._get_bot_token(session)
        if not cfg or not token or not cfg.supergroup_chat_id:
            if force_test:
                raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "Configure Bot Token and Supergroup Chat ID first.")
            return False
        if not force_test and not cfg.notifications_enabled:
            return False

        topic = (
            session.query(TELEGRAM_TOPIC_MODEL)
            .filter(
                TELEGRAM_TOPIC_MODEL.event_key == event_key
                , TELEGRAM_TOPIC_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not topic or (not force_test and not topic.is_enabled):
            if force_test:
                raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Telegram topic not found.")
            return False

        payload: Dict[str, Any] = {
            "chat_id"     : cfg.supergroup_chat_id
            , "parse_mode": "HTML"
            , "text"      : text
        }
        if topic.thread_id:
            payload["message_thread_id"] = topic.thread_id

        try:
            cls._tg_post(token, "sendMessage", payload)
            return True
        except HTTPException:
            if force_test:
                raise
            return False

    @classmethod
    def test_topic(cls, session: Session, event_key: str, actor: str) -> dict:
        topic = (
            session.query(TELEGRAM_TOPIC_MODEL)
            .filter(TELEGRAM_TOPIC_MODEL.event_key == event_key, TELEGRAM_TOPIC_MODEL.deleted_datetime.is_(None))
            .first()
        )
        if not topic:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Telegram topic not found.")
        TelegramMessenger.notify(
            event_key    = event_key
            , title      = topic.name_km or topic.name_en
            , level      = "SUCCESS"
            , summary    = "តេស្តការភ្ជាប់ប្រព័ន្ធ MSM ជោគជ័យ!"
            , fields     = {
                "Topic"     : topic.event_key
                , "Thread"  : str(topic.thread_id or "General")
                , "Actor"   : f"@{actor}"
                , "Status"  : "ONLINE"
            }
            , actor      = actor
            , session    = session
            , async_send = False
            , force_test = True
        )
        return {"ok": True, "event_key": event_key, "thread_id": topic.thread_id}

    @classmethod
    def handle_webhook(cls, session: Session, secret_header: Optional[str], update: Dict[str, Any]) -> dict:
        cfg = cls._get_or_create_config(session, create = False)
        expected_secret = cfg.webhook_secret if cfg else ""
        if not expected_secret or not secret_header or not hmac.compare_digest(expected_secret, secret_header):
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "Invalid Telegram webhook secret.")

        token = cls._get_bot_token(session)
        if not token:
            return {"ok": True, "ignored": "bot_not_configured"}

        msg = update.get("message") or {}
        if not isinstance(msg, dict):
            return {"ok": True}

        chat      = msg.get("chat") or {}
        sender    = msg.get("from") or {}
        chat_id   = chat.get("id")
        chat_type = chat.get("type") or ""
        thread_id = msg.get("message_thread_id")
        from_id   = sender.get("id")
        tg_user   = sender.get("username")
        text      = (msg.get("text") or "").strip()
        contact   = msg.get("contact")

        if not chat_id:
            return {"ok": True}

        # 0. /topicid inside a Supergroup -> report chat_id & message_thread_id (and auto-capture supergroup_chat_id!)
        if chat_type in ("group", "supergroup"):
            if text.startswith("/topicid"):
                if cfg and not cfg.supergroup_chat_id:
                    cfg.supergroup_chat_id = chat_id
                    if chat.get("title"):
                        cfg.supergroup_title = chat.get("title")
                    session.commit()
                reply_payload: Dict[str, Any] = {
                    "chat_id"     : chat_id
                    , "parse_mode": "HTML"
                    , "text"      : render_pre_card(
                        title         = "Telegram Topic Info"
                        , level       = "INFO"
                        , icon        = "📌"
                        , group_title = chat.get("title") or "Supergroup"
                        , fields      = {
                            "Group"     : chat.get("title") or "Supergroup"
                            , "Chat ID" : str(chat_id)
                            , "Thread"  : str(thread_id or "General (None)")
                        }
                    )
                }
                if thread_id:
                    reply_payload["message_thread_id"] = thread_id
                cls._tg_post(token, "sendMessage", reply_payload)
            return {"ok": True, "chat_id": chat_id, "thread_id": thread_id}

        # 1. Private chat contact shared -> link Telegram account by verified phone number
        if isinstance(contact, dict):
            if contact.get("user_id") != from_id:
                cls._tg_post(
                    token
                    , "sendMessage"
                    , {
                        "chat_id": chat_id
                        , "text" : "⚠️ សូមចុចប៊ូតុង «ចែករំលែកលេខទូរស័ព្ទ» ផ្ទាល់ខ្លួនរបស់អ្នក។\nPlease tap the Share My Phone Number button."
                    }
                )
                return {"ok": True, "linked": False}

            norm_phone = normalize_phone(contact.get("phone_number"))
            if not norm_phone:
                cls._tg_post(token, "sendMessage", {"chat_id": chat_id, "text": "⚠️ លេខទូរស័ព្ទមិនត្រឹមត្រូវ។ / Invalid phone number."})
                return {"ok": True, "linked": False}

            user = (
                session.query(USER_MODEL)
                .filter(
                    USER_MODEL.phone_number == norm_phone
                    , USER_MODEL.deleted_datetime.is_(None)
                    , USER_MODEL.is_active.is_(True)
                    , USER_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                )
                .first()
            )
            if not user:
                cls._tg_post(
                    token
                    , "sendMessage"
                    , {
                        "chat_id"     : chat_id
                        , "reply_markup": {"remove_keyboard": True}
                        , "text"      : (
                            f"❌ រកមិនឃើញគណនីដែលភ្ជាប់ជាមួយលេខ {norm_phone} ទេ។\n"
                            "សូមទាក់ទងអ្នកគ្រប់គ្រងប្រព័ន្ធដើម្បីបញ្ចូលលេខទូរស័ព្ទក្នុងគណនីរបស់អ្នកជាមុន។\n\n"
                            f"No active staff account matches {norm_phone}. Please ask your administrator to add your phone number first."
                        )
                    }
                )
                return {"ok": True, "linked": False}

            if from_id:
                session.query(USER_MODEL).filter(
                    USER_MODEL.telegram_user_id == from_id
                    , USER_MODEL.id != user.id
                ).update({USER_MODEL.telegram_user_id: None, USER_MODEL.telegram_chat_id: None}, synchronize_session = False)

            user.telegram_user_id   = from_id
            user.telegram_chat_id   = chat_id
            user.telegram_username  = tg_user
            user.telegram_linked_at = utc_now_naive()
            session.commit()

            cls._tg_post(
                token
                , "sendMessage"
                , {
                    "chat_id"     : chat_id
                    , "reply_markup": {"remove_keyboard": True}
                    , "text"      : (
                        f"✅ ភ្ជាប់គណនី Telegram ជោគជ័យ!\n"
                        f"គណនី៖ {user.full_name_kh or user.full_name} (@{user.username})\n"
                        f"លេខទូរស័ព្ទ៖ {norm_phone}\n\n"
                        "ឥឡូវនេះអ្នកអាចបើកប្រព័ន្ធ MSM ក្នុង Telegram ឬចូលតាម Telegram SSO / OTP បានហើយ។"
                    )
                }
            )
            base_url = (settings.APP_BASE_URL or "").rstrip("/")
            if base_url.startswith("https://"):
                cls._tg_post(
                    token
                    , "sendMessage"
                    , {
                        "chat_id"     : chat_id
                        , "text"      : "🏥 ចុចប៊ូតុងខាងក្រោមដើម្បីបើកប្រព័ន្ធ MSM ភ្លាមៗ៖"
                        , "reply_markup": {
                            "inline_keyboard": [[{
                                "text"    : "🏥 បើកប្រព័ន្ធ MSM (Mini App)"
                                , "web_app": {"url": base_url}
                            }]]
                        }
                    }
                )
            TelegramMessenger.notify(
                event_key = "AUTH_AUDIT"
                , title   = "Telegram Account Linked"
                , level   = "SUCCESS"
                , actor   = user.username
                , fields  = {
                    "Event"     : "TELEGRAM_LINKED"
                    , "User"    : f"{user.full_name_kh or user.full_name} (@{user.username})"
                    , "Phone"   : mask_phone(norm_phone)
                    , "Telegram": f"@{tg_user}" if tg_user else str(from_id or "")
                }
            )
            return {"ok": True, "linked": True, "username": user.username}

        # 2. Private chat /start or text -> if already linked show Mini App launcher, else ask to share phone
        if text.startswith("/start") or text:
            linked_user = None
            if from_id:
                linked_user = (
                    session.query(USER_MODEL)
                    .filter(
                        USER_MODEL.telegram_user_id == from_id
                        , USER_MODEL.deleted_datetime.is_(None)
                        , USER_MODEL.is_active.is_(True)
                        , USER_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                    )
                    .first()
                )
            base_url = (settings.APP_BASE_URL or "").rstrip("/")
            if linked_user and base_url.startswith("https://"):
                cls._tg_post(
                    token
                    , "sendMessage"
                    , {
                        "chat_id"     : chat_id
                        , "text"      : (
                            f"👋 សួស្តី {linked_user.full_name_kh or linked_user.full_name}!\n"
                            "គណនីរបស់អ្នកបានភ្ជាប់រួចរាល់ហើយ។ ចុចប៊ូតុងខាងក្រោមដើម្បីបើកប្រព័ន្ធ MSM ក្នុង Telegram៖"
                        )
                        , "reply_markup": {
                            "inline_keyboard": [[{
                                "text"    : "🏥 បើកប្រព័ន្ធ MSM (Mini App)"
                                , "web_app": {"url": base_url}
                            }]]
                        }
                    }
                )
                return {"ok": True}

            cls._tg_post(
                token
                , "sendMessage"
                , {
                    "chat_id": chat_id
                    , "text" : (
                        "👋 សួស្តី! ដើម្បីភ្ជាប់គណនី Telegram សម្រាប់ចូលប្រព័ន្ធគ្រប់គ្រងឱសថ\n"
                        "សូមចុចប៊ូតុង «📱 ចែករំលែកលេខទូរស័ព្ទ» ខាងក្រោម។\n\n"
                        "Tap the button below to link your phone number for Telegram OTP login."
                    )
                    , "reply_markup": {
                        "keyboard": [[{
                            "text"           : "📱 ចែករំលែកលេខទូរស័ព្ទ (Share Phone Number)"
                            , "request_contact": True
                        }]]
                        , "resize_keyboard"  : True
                        , "one_time_keyboard": True
                    }
                }
            )
        return {"ok": True}

    @classmethod
    def request_otp(cls, session: Session, raw_phone: str, ip_address: Optional[str] = None) -> dict:
        cfg_pub = cls.get_public_config(session)
        if not cfg_pub["enabled"]:
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "Telegram OTP login is currently disabled.")

        norm_phone = normalize_phone(raw_phone)
        if not norm_phone:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "Invalid phone number format.")

        rate_keys = [f"tg_otp:phone:{norm_phone}"]
        if ip_address:
            rate_keys.append(f"tg_otp:ip:{ip_address}")
        login_rate_limiter.enforce(rate_keys)

        user = (
            session.query(USER_MODEL)
            .filter(
                USER_MODEL.phone_number == norm_phone
                , USER_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not user:
            for k in rate_keys:
                login_rate_limiter.record_attempt(k)
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = "No account is registered with this phone number."
            )
        if not user.is_active or user.status_code != STATUS_CODE_ENUM.ACTIVE.value:
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "User account is inactive.")

        if not user.telegram_chat_id:
            return {
                "sent"          : False
                , "needs_link"  : True
                , "bot_username": cfg_pub["bot_username"]
                , "bot_url"     : cfg_pub["bot_url"]
                , "masked_phone": mask_phone(norm_phone)
            }

        cfg_row = cls._get_or_create_config(session, create = False)
        token   = cls._get_bot_token(session)
        if not token:
            raise HTTPException(status_code = status.HTTP_503_SERVICE_UNAVAILABLE, detail = "Telegram Bot is not configured.")

        expire_seconds = int(cfg_row.otp_expire_seconds or 300) if cfg_row else 300
        now            = utc_now_naive()
        session.query(AUTH_OTP_MODEL).filter(
            AUTH_OTP_MODEL.phone_number == norm_phone
            , AUTH_OTP_MODEL.consumed_at.is_(None)
            , AUTH_OTP_MODEL.deleted_datetime.is_(None)
        ).update({AUTH_OTP_MODEL.consumed_at: now}, synchronize_session = False)

        code    = f"{secrets.randbelow(1_000_000):06d}"
        otp_row = AUTH_OTP_MODEL(
            user_id        = user.id
            , phone_number = norm_phone
            , channel      = "TELEGRAM_BOT"
            , code_hash    = hash_token(f"{norm_phone}:{code}")
            , attempts     = 0
            , expires_at   = now + timedelta(seconds = expire_seconds)
            , ip_address   = ip_address
            , created_by   = user.username
        )
        session.add(otp_row)
        session.flush()

        mins = max(1, expire_seconds // 60)
        safe_name = html.escape(user.full_name_kh or user.full_name or user.username)
        safe_user = html.escape(user.username)
        cls._tg_post(
            token
            , "sendMessage"
            , {
                "chat_id"     : user.telegram_chat_id
                , "parse_mode": "HTML"
                , "text"      : (
                    f"<pre>🔐 លេខកូដចូលប្រព័ន្ធ (MSM OTP)\n"
                    f"──────────────────────────────\n"
                    f"OTP Code : {code}\n"
                    f"Account  : {safe_name} (@{safe_user})\n"
                    f"Expires  : {mins} នាទី (min)\n"
                    f"──────────────────────────────\n"
                    f"សូមកុំចែករំលែកលេខកូដនេះដល់អ្នកដទៃ</pre>"
                )
            }
        )
        for k in rate_keys:
            login_rate_limiter.record_attempt(k)
        session.commit()

        return {
            "sent"          : True
            , "needs_link"  : False
            , "expires_in"  : expire_seconds
            , "masked_phone": mask_phone(norm_phone)
        }

    @classmethod
    def verify_otp(
        cls
        , session    : Session
        , raw_phone  : str
        , code       : str
        , is_mobile  : bool          = False
        , ip_address : Optional[str] = None
        , user_agent : Optional[str] = None
    ) -> Tuple[AccessTokenResponse, str]:
        cfg = cls.get_public_config(session)
        if not cfg["enabled"]:
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "Telegram OTP login is currently disabled.")

        norm_phone = normalize_phone(raw_phone)
        clean_code = re.sub(r"\D", "", (code or "").strip())
        if not norm_phone or len(clean_code) != 6:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "Invalid phone number or 6-digit OTP code.")

        rate_keys = [f"tg_verify:phone:{norm_phone}"]
        if ip_address:
            rate_keys.append(f"tg_verify:ip:{ip_address}")
        login_rate_limiter.enforce(rate_keys)

        now     = utc_now_naive()
        otp_row = (
            session.query(AUTH_OTP_MODEL)
            .filter(
                AUTH_OTP_MODEL.phone_number == norm_phone
                , AUTH_OTP_MODEL.consumed_at.is_(None)
                , AUTH_OTP_MODEL.deleted_datetime.is_(None)
            )
            .order_by(AUTH_OTP_MODEL.created_datetime.desc())
            .first()
        )
        if not otp_row or otp_row.expires_at < now:
            for k in rate_keys:
                login_rate_limiter.record_attempt(k)
            raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED, detail = "OTP code is invalid or expired.")

        if otp_row.attempts >= OTP_MAX_ATTEMPTS:
            otp_row.consumed_at = now
            session.commit()
            raise HTTPException(status_code = status.HTTP_429_TOO_MANY_REQUESTS, detail = "Too many invalid OTP attempts. Request a new code.")

        expected_hash = hash_token(f"{norm_phone}:{clean_code}")
        if not hmac.compare_digest(otp_row.code_hash, expected_hash):
            otp_row.attempts += 1
            if otp_row.attempts >= OTP_MAX_ATTEMPTS:
                otp_row.consumed_at = now
            session.commit()
            for k in rate_keys:
                login_rate_limiter.record_attempt(k)
            raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED, detail = "Incorrect OTP code.")

        user = (
            session.query(USER_MODEL)
            .filter(
                USER_MODEL.id == otp_row.user_id
                , USER_MODEL.deleted_datetime.is_(None)
                , USER_MODEL.is_active.is_(True)
                , USER_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
            )
            .first()
        )
        if not user:
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "User account is inactive.")

        otp_row.consumed_at      = now
        user.last_login_datetime = now
        for k in rate_keys:
            login_rate_limiter.reset(k)
        login_rate_limiter.reset(f"tg_otp:phone:{norm_phone}")

        AuthService._record_login(
            session          = session
            , username       = user.username
            , login_status   = "SUCCESS"
            , user_id        = user.id
            , ip_address     = ip_address
            , user_agent     = user_agent
            , failure_reason = "Telegram OTP login"
        )
        token_data, raw_refresh, _ = AuthService._issue_session_tokens(
            session      = session
            , user       = user
            , is_mobile  = is_mobile
            , ip_address = ip_address
            , user_agent = user_agent
        )
        TelegramMessenger.notify(
            event_key = "AUTH_AUDIT"
            , title   = "Telegram OTP Login"
            , level   = "INFO"
            , actor   = user.username
            , fields  = {
                "Event"  : "TELEGRAM_OTP_LOGIN"
                , "User" : f"{user.full_name_kh or user.full_name} (@{user.username})"
                , "Phone": mask_phone(norm_phone)
                , "IP"   : ip_address or "unknown"
            }
        )
        return token_data, raw_refresh

    @classmethod
    def start_oidc_sso(cls, session: Session) -> Tuple[str, str]:
        """Generate Telegram OIDC authorization URL + encrypted PKCE/state cookie value."""
        cfg         = cls._get_or_create_config(session, create = False)
        client_id   = (cfg.oidc_client_id or "").strip() if cfg else ""
        oidc_secret = cls._get_oidc_secret(session)
        if not cfg or not cfg.login_sso_enabled or not client_id or not oidc_secret:
            raise HTTPException(
                status_code = status.HTTP_403_FORBIDDEN
                , detail    = "Telegram SSO login is currently disabled or not configured."
            )

        redirect_uri = cls._oidc_redirect_uri()
        if not redirect_uri:
            raise HTTPException(
                status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
                , detail    = "APP_BASE_URL is not configured."
            )

        state          = secrets.token_urlsafe(24)
        code_verifier  = secrets.token_urlsafe(48)
        digest         = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

        params = urlencode({
            "client_id"              : client_id
            , "redirect_uri"         : redirect_uri
            , "response_type"        : "code"
            , "scope"                : "openid profile phone telegram:bot_access"
            , "state"                : state
            , "code_challenge"       : code_challenge
            , "code_challenge_method": "S256"
        })
        authorize_url = f"{TELEGRAM_OIDC_AUTH}?{params}"
        cookie_token  = encrypt_secret(json.dumps({"s": state, "v": code_verifier}))
        return authorize_url, cookie_token

    @classmethod
    def complete_oidc_sso(
        cls
        , session      : Session
        , code         : str
        , state        : str
        , cookie_token : Optional[str]
        , is_mobile    : bool          = False
        , ip_address   : Optional[str] = None
        , user_agent   : Optional[str] = None
    ) -> Tuple[AccessTokenResponse, str]:
        """Exchange Telegram OIDC authorization code, verify RS256 id_token via JWKS, and sign in staff user."""
        cfg         = cls._get_or_create_config(session, create = False)
        client_id   = (cfg.oidc_client_id or "").strip() if cfg else ""
        oidc_secret = cls._get_oidc_secret(session)
        if not cfg or not cfg.login_sso_enabled or not client_id or not oidc_secret:
            raise HTTPException(
                status_code = status.HTTP_403_FORBIDDEN
                , detail    = "Telegram SSO login is currently disabled."
            )

        if not cookie_token:
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "SSO session expired. Please try signing in with Telegram again."
            )
        try:
            saved = json.loads(decrypt_secret(cookie_token))
        except Exception:
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "Invalid SSO session state. Please try again."
            )

        expected_state = saved.get("s") or ""
        code_verifier  = saved.get("v") or ""
        if not expected_state or not state or not hmac.compare_digest(expected_state, state):
            raise HTTPException(
                status_code = status.HTTP_400_BAD_REQUEST
                , detail    = "SSO state mismatch. Please try signing in again."
            )

        redirect_uri = cls._oidc_redirect_uri()
        basic_creds  = base64.b64encode(f"{client_id}:{oidc_secret}".encode("utf-8")).decode("ascii")
        try:
            with httpx.Client(timeout = 12.0) as client:
                resp = client.post(
                    TELEGRAM_OIDC_TOKEN
                    , headers = {
                        "Authorization" : f"Basic {basic_creds}"
                        , "Content-Type": "application/x-www-form-urlencoded"
                    }
                    , data = {
                        "grant_type"     : "authorization_code"
                        , "code"         : code
                        , "redirect_uri" : redirect_uri
                        , "client_id"    : client_id
                        , "code_verifier": code_verifier
                    }
                )
            token_payload = resp.json()
        except Exception as exc:
            logger.error("TelegramAuthService.complete_oidc_sso token exchange failed", f"error: {exc}")
            raise HTTPException(
                status_code = status.HTTP_502_BAD_GATEWAY
                , detail    = "Unable to reach Telegram OAuth server."
            )

        id_token = token_payload.get("id_token")
        if resp.status_code >= 400 or not id_token:
            err_desc = token_payload.get("error_description") or token_payload.get("error") or "Telegram authorization failed."
            logger.warn("TelegramAuthService.complete_oidc_sso token error", f"detail: {err_desc}")
            raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED, detail = err_desc)

        try:
            signing_key = _OIDC_JWK_CLIENT.get_signing_key_from_jwt(id_token)
            claims      = jwt.decode(
                id_token
                , signing_key.key
                , algorithms = ["RS256", "ES256"]
                , audience   = str(client_id)
                , issuer     = TELEGRAM_OIDC_ISS
            )
        except Exception as exc:
            logger.warn("TelegramAuthService.complete_oidc_sso id_token verify failed", f"error: {exc}")
            raise HTTPException(
                status_code = status.HTTP_401_UNAUTHORIZED
                , detail    = "Failed to verify Telegram ID token."
            )

        tg_id_raw   = claims.get("id")
        tg_id       = int(tg_id_raw) if tg_id_raw is not None and str(tg_id_raw).isdigit() else None
        tg_username = claims.get("preferred_username")
        raw_phone   = claims.get("phone_number")
        norm_phone  = normalize_phone(raw_phone) if raw_phone else None

        user = None
        if tg_id is not None:
            user = (
                session.query(USER_MODEL)
                .filter(
                    USER_MODEL.telegram_user_id == tg_id
                    , USER_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
        if not user and norm_phone:
            user = (
                session.query(USER_MODEL)
                .filter(
                    USER_MODEL.phone_number == norm_phone
                    , USER_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )

        if not user:
            TelegramMessenger.notify(
                event_key = "SOC_ALERTS"
                , title   = "Unregistered Telegram SSO Attempt"
                , level   = "WARNING"
                , fields  = {
                    "Event"     : "TELEGRAM_SSO_UNREGISTERED"
                    , "Telegram": f"@{tg_username}" if tg_username else str(tg_id or "unknown")
                    , "Phone"   : mask_phone(norm_phone) if norm_phone else "not shared"
                    , "IP"      : ip_address or "unknown"
                }
            )
            raise HTTPException(
                status_code = status.HTTP_404_NOT_FOUND
                , detail    = (
                    "No staff account matches your Telegram phone number. "
                    "Please ask your administrator to add your phone number to your account first."
                )
            )

        if not user.is_active or user.status_code != STATUS_CODE_ENUM.ACTIVE.value:
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "User account is inactive.")

        now = utc_now_naive()
        if tg_id is not None:
            session.query(USER_MODEL).filter(
                USER_MODEL.telegram_user_id == tg_id
                , USER_MODEL.id != user.id
            ).update({USER_MODEL.telegram_user_id: None, USER_MODEL.telegram_chat_id: None}, synchronize_session = False)
            user.telegram_user_id = tg_id
            if not user.telegram_chat_id:
                user.telegram_chat_id = tg_id
        if tg_username:
            user.telegram_username = tg_username
        if not user.telegram_linked_at:
            user.telegram_linked_at = now
        user.last_login_datetime = now

        AuthService._record_login(
            session          = session
            , username       = user.username
            , login_status   = "SUCCESS"
            , user_id        = user.id
            , ip_address     = ip_address
            , user_agent     = user_agent
            , failure_reason = "Telegram OIDC SSO login"
        )
        token_data, raw_refresh, _ = AuthService._issue_session_tokens(
            session      = session
            , user       = user
            , is_mobile  = is_mobile
            , ip_address = ip_address
            , user_agent = user_agent
        )
        TelegramMessenger.notify(
            event_key = "AUTH_AUDIT"
            , title   = "Telegram SSO Login"
            , level   = "SUCCESS"
            , actor   = user.username
            , fields  = {
                "Event"     : "TELEGRAM_OIDC_SSO_LOGIN"
                , "User"    : f"{user.full_name_kh or user.full_name} (@{user.username})"
                , "Telegram": f"@{tg_username}" if tg_username else str(tg_id or "")
                , "Phone"   : mask_phone(norm_phone) if norm_phone else "linked"
                , "IP"      : ip_address or "unknown"
            }
        )
        return token_data, raw_refresh

    @staticmethod
    def verify_miniapp_init_data(init_data: str, bot_token: str, max_age_seconds: int = 300) -> Dict[str, Any]:
        """Verify Telegram Mini App initData HMAC-SHA256 signature and auth_date freshness."""
        raw = (init_data or "").strip()
        if not raw or not bot_token:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "Missing Telegram Mini App initData.")

        params = dict(parse_qsl(raw, keep_blank_values = True))
        received_hash = params.pop("hash", "")
        if not received_hash:
            raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED, detail = "Missing Telegram initData hash.")

        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        secret_key        = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        computed_hash     = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(computed_hash, received_hash):
            raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED, detail = "Invalid Telegram Mini App signature.")

        try:
            auth_date = int(params.get("auth_date") or "0")
        except ValueError:
            auth_date = 0
        now_ts = int(datetime.now(timezone.utc).timestamp())
        if not auth_date or abs(now_ts - auth_date) > max_age_seconds:
            raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED, detail = "Telegram Mini App session expired. Please reopen the app.")

        user_raw = params.get("user") or "{}"
        try:
            tg_user = json.loads(user_raw)
        except Exception:
            tg_user = {}
        if not isinstance(tg_user, dict) or not tg_user.get("id"):
            raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED, detail = "Invalid Telegram Mini App user payload.")

        return {
            "auth_date" : auth_date
            , "user"    : tg_user
            , "start_param": params.get("start_param")
        }

    @classmethod
    def authenticate_miniapp(
        cls
        , session    : Session
        , init_data  : str
        , is_mobile  : bool          = False
        , ip_address : Optional[str] = None
        , user_agent : Optional[str] = None
    ) -> Tuple[dict, Optional[str], Optional[str]]:
        """Authenticate a Telegram Mini App session. Returns (payload_dict, raw_refresh_token, csrf_token)."""
        cfg   = cls._get_or_create_config(session, create = False)
        token = cls._get_bot_token(session)
        if not cfg or not token or not (cfg.login_sso_enabled or cfg.login_otp_enabled):
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "Telegram login is currently disabled.")

        verified    = cls.verify_miniapp_init_data(init_data, token)
        tg_user     = verified["user"]
        tg_id       = int(tg_user["id"])
        tg_username = tg_user.get("username")

        user = (
            session.query(USER_MODEL)
            .filter(
                USER_MODEL.telegram_user_id == tg_id
                , USER_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not user:
            return (
                {
                    "linked"             : False
                    , "needs_link"       : True
                    , "telegram_user_id" : tg_id
                    , "telegram_username": tg_username
                    , "bot_username"     : (cfg.bot_username or "").strip() or None
                }
                , None
                , None
            )

        if not user.is_active or user.status_code != STATUS_CODE_ENUM.ACTIVE.value:
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "User account is inactive.")

        now = utc_now_naive()
        if tg_username:
            user.telegram_username = tg_username
        if not user.telegram_chat_id:
            user.telegram_chat_id = tg_id
        user.last_login_datetime = now

        AuthService._record_login(
            session          = session
            , username       = user.username
            , login_status   = "SUCCESS"
            , user_id        = user.id
            , ip_address     = ip_address
            , user_agent     = user_agent
            , failure_reason = "Telegram Mini App login"
        )
        token_data, raw_refresh, _ = AuthService._issue_session_tokens(
            session      = session
            , user       = user
            , is_mobile  = is_mobile
            , ip_address = ip_address
            , user_agent = user_agent
        )
        TelegramMessenger.notify(
            event_key = "AUTH_AUDIT"
            , title   = "Telegram Mini App Login"
            , level   = "SUCCESS"
            , actor   = user.username
            , fields  = {
                "Event"     : "TELEGRAM_MINIAPP_LOGIN"
                , "User"    : f"{user.full_name_kh or user.full_name} (@{user.username})"
                , "Telegram": f"@{tg_username}" if tg_username else str(tg_id)
                , "IP"      : ip_address or "unknown"
            }
        )
        return (
            {
                "linked"      : True
                , "needs_link": False
                , "auth"      : token_data.model_dump()
            }
            , raw_refresh
            , token_data.csrf_token
        )
