from datetime import timedelta
import hmac
import re
import secrets
from typing import Any, Dict, Optional, Tuple

from fastapi        import HTTPException, status
import httpx
from sqlalchemy.orm import Session

from app.core.config            import settings
from app.core.constants         import utc_now_naive
from app.core.enum              import STATUS_CODE_ENUM
from app.core.log               import logger
from app.core.rate_limiter      import login_rate_limiter
from app.core.security          import decrypt_secret, encrypt_secret, hash_token, mask_secret
from app.models.base_data_model import APP_SETTING_MODEL
from app.models.data_model      import AUTH_OTP_MODEL, USER_MODEL
from app.schemas.auth_schema    import AccessTokenResponse
from app.services.auth_service  import AuthService

TELEGRAM_API_BASE = "https://api.telegram.org"
OTP_EXPIRE_SECONDS = 300  # 5 minutes
OTP_MAX_ATTEMPTS   = 5

_KEY_ENABLED        = "telegram_login_enabled"
_KEY_BOT_TOKEN_ENC  = "telegram_bot_token_enc"
_KEY_BOT_USERNAME   = "telegram_bot_username"
_KEY_WEBHOOK_SECRET = "telegram_webhook_secret"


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
    """Free Telegram Bot OTP login & contact linking."""

    @staticmethod
    def _get_setting(session: Session, key: str, default: str = "") -> str:
        try:
            row = (
                session.query(APP_SETTING_MODEL.value)
                .filter(
                    APP_SETTING_MODEL.key == key
                    , APP_SETTING_MODEL.deleted_datetime.is_(None)
                )
                .first()
            )
            if row and row[0] is not None:
                return str(row[0]).strip()
        except Exception:
            session.rollback()
        return default

    @staticmethod
    def _set_setting(session: Session, key: str, value: str, description: str, actor: str) -> None:
        now = utc_now_naive()
        row = session.query(APP_SETTING_MODEL).filter(APP_SETTING_MODEL.key == key).first()
        if row:
            row.value            = value
            row.status_code      = STATUS_CODE_ENUM.ACTIVE.value
            row.deleted_datetime = None
            row.deleted_by       = None
            row.updated_by       = actor
            row.updated_datetime = now
        else:
            session.add(
                APP_SETTING_MODEL(
                    key           = key
                    , value       = value
                    , description = description
                    , status_code = STATUS_CODE_ENUM.ACTIVE.value
                    , created_by  = actor
                )
            )

    @classmethod
    def _get_bot_token(cls, session: Session) -> Optional[str]:
        enc = cls._get_setting(session, _KEY_BOT_TOKEN_ENC, "")
        if not enc:
            return None
        try:
            return decrypt_secret(enc)
        except Exception:
            return None

    @classmethod
    def _ensure_webhook_secret(cls, session: Session, actor: str = "SYSTEM") -> str:
        secret = cls._get_setting(session, _KEY_WEBHOOK_SECRET, "")
        if secret:
            return secret
        secret = secrets.token_urlsafe(32)
        cls._set_setting(session, _KEY_WEBHOOK_SECRET, secret, "Telegram Bot webhook secret token", actor)
        session.commit()
        return secret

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

    @classmethod
    def get_public_config(cls, session: Session) -> dict:
        enabled      = cls._get_setting(session, _KEY_ENABLED, "false").lower() in ("true", "1", "yes", "on")
        has_token    = bool(cls._get_bot_token(session))
        bot_username = cls._get_setting(session, _KEY_BOT_USERNAME, "")
        return {
            "enabled"       : enabled and has_token
            , "bot_username": bot_username or None
            , "bot_url"     : f"https://t.me/{bot_username}" if bot_username else None
        }

    @classmethod
    def get_admin_config(cls, session: Session) -> dict:
        enabled      = cls._get_setting(session, _KEY_ENABLED, "false").lower() in ("true", "1", "yes", "on")
        token        = cls._get_bot_token(session)
        bot_username = cls._get_setting(session, _KEY_BOT_USERNAME, "")
        base_url     = (settings.APP_BASE_URL or "").rstrip("/")
        webhook_url  = f"{base_url}{settings.API_V1_STR}/auth/telegram/webhook" if base_url else ""
        return {
            "enabled"           : enabled
            , "configured"      : bool(token)
            , "bot_token_masked": mask_secret(token) if token else ""
            , "bot_username"    : bot_username
            , "bot_url"         : f"https://t.me/{bot_username}" if bot_username else ""
            , "webhook_url"     : webhook_url
        }

    @classmethod
    def update_admin_config(
        cls
        , session   : Session
        , enabled   : Optional[bool]
        , bot_token : Optional[str]
        , actor     : str
    ) -> dict:
        if enabled is not None:
            cls._set_setting(
                session
                , _KEY_ENABLED
                , "true" if enabled else "false"
                , "Enable Telegram Bot phone OTP login"
                , actor
            )
        clean_token = (bot_token or "").strip()
        if clean_token:
            # Verify token with Telegram getMe and capture bot username
            me = cls._tg_post(clean_token, "getMe")
            username = (me.get("username") or "").strip()
            cls._set_setting(session, _KEY_BOT_TOKEN_ENC, encrypt_secret(clean_token), "Encrypted Telegram Bot token", actor)
            if username:
                cls._set_setting(session, _KEY_BOT_USERNAME, username, "Telegram Bot username", actor)
        session.commit()
        return cls.get_admin_config(session)

    @classmethod
    def setup_webhook(cls, session: Session, actor: str) -> dict:
        token = cls._get_bot_token(session)
        if not token:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "Telegram Bot token is not configured.")
        me       = cls._tg_post(token, "getMe")
        username = (me.get("username") or "").strip()
        if username:
            cls._set_setting(session, _KEY_BOT_USERNAME, username, "Telegram Bot username", actor)

        secret      = cls._ensure_webhook_secret(session, actor)
        base_url    = (settings.APP_BASE_URL or "").rstrip("/")
        if not base_url:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "APP_BASE_URL is not configured.")
        webhook_url = f"{base_url}{settings.API_V1_STR}/auth/telegram/webhook"
        cls._tg_post(
            token
            , "setWebhook"
            , {
                "url"              : webhook_url
                , "secret_token"   : secret
                , "allowed_updates": ["message"]
            }
        )
        session.commit()
        return {
            "ok"            : True
            , "bot_username": username
            , "bot_url"     : f"https://t.me/{username}" if username else ""
            , "webhook_url" : webhook_url
        }

    @classmethod
    def handle_webhook(cls, session: Session, secret_header: Optional[str], update: Dict[str, Any]) -> dict:
        expected_secret = cls._get_setting(session, _KEY_WEBHOOK_SECRET, "")
        if not expected_secret or not secret_header or not hmac.compare_digest(expected_secret, secret_header):
            raise HTTPException(status_code = status.HTTP_403_FORBIDDEN, detail = "Invalid Telegram webhook secret.")

        token = cls._get_bot_token(session)
        if not token:
            return {"ok": True, "ignored": "bot_not_configured"}

        msg = update.get("message") or {}
        if not isinstance(msg, dict):
            return {"ok": True}

        chat    = msg.get("chat") or {}
        sender  = msg.get("from") or {}
        chat_id = chat.get("id")
        from_id = sender.get("id")
        tg_user = sender.get("username")
        text    = (msg.get("text") or "").strip()
        contact = msg.get("contact")

        if not chat_id:
            return {"ok": True}

        # 1. Contact shared -> link Telegram account by verified phone number
        if isinstance(contact, dict):
            # Security: ensure the sender shared THEIR OWN phone number, not someone else's contact card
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

            # Detach previous user if same telegram_user_id was linked elsewhere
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
                        "ឥឡូវនេះអ្នកអាចត្រឡប់ទៅទំព័រចូលប្រព័ន្ធ ហើយចូលដោយប្រើ Telegram OTP បានហើយ។"
                    )
                }
            )
            return {"ok": True, "linked": True, "username": user.username}

        # 2. /start or any text -> ask user to tap "Share Phone Number" button
        if text.startswith("/start") or text:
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
        cfg = cls.get_public_config(session)
        if not cfg["enabled"]:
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
                , "bot_username": cfg["bot_username"]
                , "bot_url"     : cfg["bot_url"]
                , "masked_phone": mask_phone(norm_phone)
            }

        token = cls._get_bot_token(session)
        if not token:
            raise HTTPException(status_code = status.HTTP_503_SERVICE_UNAVAILABLE, detail = "Telegram Bot is not configured.")

        now = utc_now_naive()
        # Invalidate previous unconsumed OTPs for this phone
        session.query(AUTH_OTP_MODEL).filter(
            AUTH_OTP_MODEL.phone_number == norm_phone
            , AUTH_OTP_MODEL.consumed_at.is_(None)
            , AUTH_OTP_MODEL.deleted_datetime.is_(None)
        ).update({AUTH_OTP_MODEL.consumed_at: now}, synchronize_session = False)

        code = f"{secrets.randbelow(1_000_000):06d}"
        otp_row = AUTH_OTP_MODEL(
            user_id        = user.id
            , phone_number = norm_phone
            , channel      = "TELEGRAM_BOT"
            , code_hash    = hash_token(f"{norm_phone}:{code}")
            , attempts     = 0
            , expires_at   = now + timedelta(seconds = OTP_EXPIRE_SECONDS)
            , ip_address   = ip_address
            , created_by   = user.username
        )
        session.add(otp_row)
        session.flush()

        cls._tg_post(
            token
            , "sendMessage"
            , {
                "chat_id"   : user.telegram_chat_id
                , "parse_mode": "HTML"
                , "text"    : (
                    f"🔐 <b>លេខកូដចូលប្រព័ន្ធ (OTP): <code>{code}</code></b>\n\n"
                    f"គណនី៖ {user.full_name_kh or user.full_name} (@{user.username})\n"
                    "សុពលភាព៖ ៥ នាទី។ សូមកុំចែករំលែកលេខកូដនេះដល់អ្នកដទៃ។"
                )
            }
        )
        for k in rate_keys:
            login_rate_limiter.record_attempt(k)
        session.commit()

        return {
            "sent"          : True
            , "needs_link"  : False
            , "expires_in"  : OTP_EXPIRE_SECONDS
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

        now = utc_now_naive()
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
            session        = session
            , username     = user.username
            , login_status = "SUCCESS"
            , user_id      = user.id
            , ip_address   = ip_address
            , user_agent   = user_agent
            , detail       = "Telegram OTP login"
        )
        token_data, raw_refresh, _ = AuthService._issue_session_tokens(
            session      = session
            , user       = user
            , is_mobile  = is_mobile
            , ip_address = ip_address
            , user_agent = user_agent
        )
        return token_data, raw_refresh
