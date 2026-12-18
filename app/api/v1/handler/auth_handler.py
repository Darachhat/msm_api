from typing import Any, Dict, List, Optional
from uuid   import UUID

from fastapi        import APIRouter, Body, Depends, File, Header, Request, Response, UploadFile
from pydantic       import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps.auth_deps          import get_current_user, is_mobile_client, require_csrf_if_web, require_roles
from app.core.config                 import settings
from app.core.db                     import getSession
from app.core.enum                   import ADMIN_ROLE_CODES
from app.models.data_model           import USER_MODEL
from app.schemas.auth_schema         import (
    AccessTokenResponse
    , ChangePasswordRequest
    , LoginRequest
    , RefreshTokenBody
    , RegisterRequest
    , SessionResponse
    , UpdateProfileRequest
    , UserResponse
)
from app.schemas.base_schema         import IResponseBase
from app.services.auth_service          import AuthService
from app.services.permission_service    import PermissionService
from app.services.setting_service       import SettingService
from app.services.telegram_auth_service import TelegramAuthService

router = APIRouter()


def _set_auth_cookies(
    response        : Response
    , refresh_token : str
    , csrf_token    : str
) -> None:
    """Set HttpOnly Secure SameSite refresh cookie + JS-readable double-submit CSRF cookie (web clients)."""
    max_age      = settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS * 86400
    cookie_extra = {"domain": settings.COOKIE_DOMAIN} if settings.COOKIE_DOMAIN else {}

    response.set_cookie(
        key        = settings.COOKIE_REFRESH_NAME
        , value    = refresh_token
        , httponly = True
        , secure   = settings.COOKIE_SECURE
        , samesite = settings.COOKIE_SAMESITE
        , max_age  = max_age
        , path     = settings.COOKIE_REFRESH_PATH
        , **cookie_extra
    )
    response.set_cookie(
        key        = settings.COOKIE_CSRF_NAME
        , value    = csrf_token
        , httponly = False
        , secure   = settings.COOKIE_SECURE
        , samesite = settings.COOKIE_SAMESITE
        , max_age  = max_age
        , path     = "/"
        , **cookie_extra
    )


def _clear_auth_cookies(response: Response) -> None:
    cookie_extra = {"domain": settings.COOKIE_DOMAIN} if settings.COOKIE_DOMAIN else {}
    response.delete_cookie(
        key    = settings.COOKIE_REFRESH_NAME
        , path = settings.COOKIE_REFRESH_PATH
        , **cookie_extra
    )
    response.delete_cookie(
        key    = settings.COOKIE_CSRF_NAME
        , path = "/"
        , **cookie_extra
    )


def _extract_refresh_token(request: Request, body: Optional[RefreshTokenBody]) -> Optional[str]:
    """Read opaque refresh token from JSON body for mobile clients, or HttpOnly cookie for web clients."""
    if is_mobile_client(request):
        return body.refresh_token if body else None
    return request.cookies.get(settings.COOKIE_REFRESH_NAME)


@router.post(
    "/register"
    , response_model = IResponseBase[UserResponse]
    , summary        = "Register a new user (Admin only)"
)
def register(
    payload        : RegisterRequest
    , request      : Request
    , current_user : USER_MODEL = Depends(require_roles(list(ADMIN_ROLE_CODES)))
    , session      : Session    = Depends(getSession)
):
    ip_address = request.client.host if request.client else None
    user       = AuthService.register(
        session      = session
        , payload    = payload
        , created_by = current_user.username
        , ip_address = ip_address
    )
    return IResponseBase(
        data      = UserResponse.model_validate(user)
        , message = "User registered successfully"
    )


@router.post(
    "/login"
    , response_model = IResponseBase[AccessTokenResponse]
    , summary        = "Login (Web: HttpOnly cookie + CSRF; Mobile with X-Client-Type: mobile: opaque refresh_token in JSON)"
)
def login(
    payload    : LoginRequest
    , request  : Request
    , response : Response
    , session  : Session = Depends(getSession)
):
    mobile     = is_mobile_client(request)
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    token_data, raw_refresh_token = AuthService.login(
        session      = session
        , payload    = payload
        , is_mobile  = mobile
        , ip_address = ip_address
        , user_agent = user_agent
    )
    if not mobile and token_data.csrf_token:
        _set_auth_cookies(
            response        = response
            , refresh_token = raw_refresh_token
            , csrf_token    = token_data.csrf_token
        )
    return IResponseBase(
        data      = token_data
        , message = "Login successful"
    )


@router.post(
    "/refresh"
    , response_model = IResponseBase[AccessTokenResponse]
    , summary        = "Rotate opaque refresh token (cookie for web, JSON body for mobile) and issue a new RS256 access token"
    , dependencies   = [Depends(require_csrf_if_web)]
)
def refresh(
    request    : Request
    , response : Response
    , payload  : Optional[RefreshTokenBody] = Body(default = None)
    , session  : Session                    = Depends(getSession)
):
    mobile     = is_mobile_client(request)
    raw_token  = _extract_refresh_token(request, payload)
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    try:
        token_data, new_refresh_token = AuthService.refresh(
            session             = session
            , refresh_token_str = raw_token
            , is_mobile         = mobile
            , ip_address        = ip_address
            , user_agent        = user_agent
        )
    except Exception:
        if not mobile:
            _clear_auth_cookies(response)
        raise

    if not mobile and token_data.csrf_token:
        _set_auth_cookies(
            response        = response
            , refresh_token = new_refresh_token
            , csrf_token    = token_data.csrf_token
        )
    return IResponseBase(
        data      = token_data
        , message = "Token refreshed"
    )


@router.post(
    "/logout"
    , response_model = IResponseBase[None]
    , summary        = "Revoke current refresh session (cookie for web, JSON body for mobile)"
    , dependencies   = [Depends(require_csrf_if_web)]
)
def logout(
    request    : Request
    , response : Response
    , payload  : Optional[RefreshTokenBody] = Body(default = None)
    , session  : Session                    = Depends(getSession)
):
    mobile     = is_mobile_client(request)
    raw_token  = _extract_refresh_token(request, payload)
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    AuthService.logout(
        session             = session
        , refresh_token_str = raw_token
        , ip_address        = ip_address
        , user_agent        = user_agent
    )
    if not mobile:
        _clear_auth_cookies(response)
    return IResponseBase(message = "Logged out successfully")


@router.post(
    "/logout-all"
    , response_model = IResponseBase[dict]
    , summary        = "Revoke all active sessions and invalidate existing access tokens via token_version"
)
def logout_all(
    request        : Request
    , response     : Response
    , current_user : USER_MODEL = Depends(get_current_user)
    , session      : Session    = Depends(getSession)
):
    ip_address    = request.client.host if request.client else None
    user_agent    = request.headers.get("user-agent")
    revoked_count = AuthService.logout_all(
        session        = session
        , current_user = current_user
        , ip_address   = ip_address
        , user_agent   = user_agent
    )
    if not is_mobile_client(request):
        _clear_auth_cookies(response)
    return IResponseBase(
        data      = {"revoked_sessions": revoked_count}
        , message = "All sessions revoked successfully"
    )


def _build_user_response(session: Session, user: USER_MODEL) -> UserResponse:
    user_data                      = UserResponse.model_validate(user)
    avatar_url, cover_url          = SettingService.resolve_user_media_urls(session, user)
    user_data.avatar_url           = avatar_url
    user_data.cover_url            = cover_url
    user_data.permissions          = PermissionService.get_effective_permissions_map(
        session     = session
        , role_code = user.role_code
    )
    return user_data


@router.get(
    "/me"
    , response_model = IResponseBase[UserResponse]
    , summary        = "Get current authenticated user and effective RBAC permissions"
)
def me(
    current_user : USER_MODEL = Depends(get_current_user)
    , session    : Session    = Depends(getSession)
):
    return IResponseBase(data = _build_user_response(session, current_user))


@router.put(
    "/me"
    , response_model = IResponseBase[UserResponse]
    , summary        = "Update current authenticated user's own profile"
)
def update_me(
    payload        : UpdateProfileRequest
    , current_user : USER_MODEL = Depends(get_current_user)
    , session      : Session    = Depends(getSession)
):
    updated = AuthService.update_profile(
        session        = session
        , current_user = current_user
        , payload      = payload
    )
    return IResponseBase(
        data      = _build_user_response(session, updated)
        , message = "Profile updated successfully"
    )


@router.post(
    "/me/avatar"
    , response_model = IResponseBase[dict]
    , summary        = "Upload current user's profile avatar to Cloudflare R2"
)
async def upload_my_avatar(
    file           : UploadFile = File(...)
    , current_user : USER_MODEL = Depends(get_current_user)
    , session      : Session    = Depends(getSession)
):
    content = await file.read()
    url = SettingService.upload_user_media(
        session        = session
        , user         = current_user
        , kind         = "avatar"
        , content      = content
        , content_type = file.content_type or ""
        , filename     = file.filename or "avatar.jpg"
    )
    return IResponseBase(data = {"avatar_url": url}, message = "Avatar updated")


@router.delete(
    "/me/avatar"
    , response_model = IResponseBase[dict]
    , summary        = "Reset current user's profile avatar to default"
)
def delete_my_avatar(
    current_user : USER_MODEL = Depends(get_current_user)
    , session    : Session    = Depends(getSession)
):
    SettingService.delete_user_media(session, current_user, "avatar")
    return IResponseBase(data = {"avatar_url": None}, message = "Avatar reset")


@router.post(
    "/me/cover"
    , response_model = IResponseBase[dict]
    , summary        = "Upload current user's profile cover to Cloudflare R2"
)
async def upload_my_cover(
    file           : UploadFile = File(...)
    , current_user : USER_MODEL = Depends(get_current_user)
    , session      : Session    = Depends(getSession)
):
    content = await file.read()
    url = SettingService.upload_user_media(
        session        = session
        , user         = current_user
        , kind         = "cover"
        , content      = content
        , content_type = file.content_type or ""
        , filename     = file.filename or "cover.jpg"
    )
    return IResponseBase(data = {"cover_url": url}, message = "Cover updated")


@router.delete(
    "/me/cover"
    , response_model = IResponseBase[dict]
    , summary        = "Reset current user's profile cover to default"
)
def delete_my_cover(
    current_user : USER_MODEL = Depends(get_current_user)
    , session    : Session    = Depends(getSession)
):
    SettingService.delete_user_media(session, current_user, "cover")
    return IResponseBase(data = {"cover_url": None}, message = "Cover reset")


@router.post(
    "/change-password"
    , response_model = IResponseBase[None]
    , summary        = "Change password for the authenticated user"
)
def change_password(
    payload        : ChangePasswordRequest
    , request      : Request
    , current_user : USER_MODEL = Depends(get_current_user)
    , session      : Session    = Depends(getSession)
):
    raw_cookie = request.cookies.get(settings.COOKIE_REFRESH_NAME)
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    AuthService.change_password(
        session             = session
        , current_user      = current_user
        , payload           = payload
        , refresh_token_str = raw_cookie
        , ip_address        = ip_address
        , user_agent        = user_agent
    )
    return IResponseBase(message = "Password changed successfully")


@router.get(
    "/sessions"
    , response_model = IResponseBase[List[SessionResponse]]
    , summary        = "List active device sessions for the authenticated user"
)
def sessions(
    request        : Request
    , current_user : USER_MODEL = Depends(get_current_user)
    , session      : Session    = Depends(getSession)
):
    raw_cookie = request.cookies.get(settings.COOKIE_REFRESH_NAME)
    items      = AuthService.list_sessions(
        session             = session
        , current_user      = current_user
        , refresh_token_str = raw_cookie
    )
    return IResponseBase(data = items)


@router.delete(
    "/sessions/{session_id}"
    , response_model = IResponseBase[None]
    , summary        = "Revoke a specific device session (owner or ADMIN only)"
)
def revoke_session(
    session_id     : UUID
    , request      : Request
    , current_user : USER_MODEL = Depends(get_current_user)
    , session      : Session    = Depends(getSession)
):
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    AuthService.revoke_session(
        session        = session
        , current_user = current_user
        , session_id   = session_id
        , ip_address   = ip_address
        , user_agent   = user_agent
    )
    return IResponseBase(message = "Session revoked successfully")


class TelegramRequestOtpBody(BaseModel):
    phone_number : str = Field(..., min_length = 8, max_length = 30)


class TelegramVerifyOtpBody(BaseModel):
    phone_number : str = Field(..., min_length = 8, max_length = 30)
    code         : str = Field(..., min_length = 4, max_length = 12)


@router.get(
    "/telegram/config"
    , response_model = IResponseBase[dict]
    , summary        = "Public Telegram Bot OTP availability & bot link"
)
def telegram_public_config(session: Session = Depends(getSession)):
    return IResponseBase(data = TelegramAuthService.get_public_config(session))


@router.post(
    "/telegram/request-otp"
    , response_model = IResponseBase[dict]
    , summary        = "Send a 6-digit login OTP via Telegram Bot to the user's linked phone number"
)
def telegram_request_otp(
    payload   : TelegramRequestOtpBody
    , request : Request
    , session : Session = Depends(getSession)
):
    ip_address = request.client.host if request.client else None
    res        = TelegramAuthService.request_otp(session, payload.phone_number, ip_address = ip_address)
    return IResponseBase(data = res, message = "OTP sent via Telegram" if res.get("sent") else "Link Telegram first")


@router.post(
    "/telegram/verify-otp"
    , response_model = IResponseBase[AccessTokenResponse]
    , summary        = "Verify Telegram 6-digit OTP and sign in"
)
def telegram_verify_otp(
    payload    : TelegramVerifyOtpBody
    , request  : Request
    , response : Response
    , session  : Session = Depends(getSession)
):
    mobile     = is_mobile_client(request)
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    token_data, raw_refresh_token = TelegramAuthService.verify_otp(
        session      = session
        , raw_phone  = payload.phone_number
        , code       = payload.code
        , is_mobile  = mobile
        , ip_address = ip_address
        , user_agent = user_agent
    )
    if not mobile and token_data.csrf_token:
        _set_auth_cookies(
            response        = response
            , refresh_token = raw_refresh_token
            , csrf_token    = token_data.csrf_token
        )
    return IResponseBase(data = token_data, message = "Login successful")


@router.post(
    "/telegram/webhook"
    , response_model = dict
    , summary        = "Telegram Bot webhook for /start and contact phone linking"
)
def telegram_webhook(
    update        : Dict[str, Any]
    , secret      : Optional[str] = Header(None, alias = "X-Telegram-Bot-Api-Secret-Token")
    , session     : Session       = Depends(getSession)
):
    return TelegramAuthService.handle_webhook(session, secret, update)


TG_OIDC_COOKIE_NAME = "msm_tg_oidc"


class TelegramSsoCallbackBody(BaseModel):
    code  : str = Field(..., min_length = 4, max_length = 1024)
    state : str = Field(..., min_length = 8, max_length = 256)


@router.get(
    "/telegram/sso/start"
    , response_model = IResponseBase[dict]
    , summary        = "Start Telegram OpenID Connect (OIDC) SSO authorization flow with PKCE"
)
def telegram_sso_start(
    response  : Response
    , session : Session = Depends(getSession)
):
    authorize_url, cookie_token = TelegramAuthService.start_oidc_sso(session)
    cookie_extra = {"domain": settings.COOKIE_DOMAIN} if settings.COOKIE_DOMAIN else {}
    response.set_cookie(
        key        = TG_OIDC_COOKIE_NAME
        , value    = cookie_token
        , httponly = True
        , secure   = settings.COOKIE_SECURE
        , samesite = "lax"
        , max_age  = 300
        , path     = f"{settings.API_V1_STR}/auth/telegram/sso"
        , **cookie_extra
    )
    return IResponseBase(data = {"authorize_url": authorize_url})


@router.post(
    "/telegram/sso/callback"
    , response_model = IResponseBase[AccessTokenResponse]
    , summary        = "Complete Telegram OIDC SSO callback and sign in"
)
def telegram_sso_callback(
    payload    : TelegramSsoCallbackBody
    , request  : Request
    , response : Response
    , session  : Session = Depends(getSession)
):
    mobile       = is_mobile_client(request)
    ip_address   = request.client.host if request.client else None
    user_agent   = request.headers.get("user-agent")
    cookie_token = request.cookies.get(TG_OIDC_COOKIE_NAME)
    cookie_extra = {"domain": settings.COOKIE_DOMAIN} if settings.COOKIE_DOMAIN else {}
    response.delete_cookie(
        key    = TG_OIDC_COOKIE_NAME
        , path = f"{settings.API_V1_STR}/auth/telegram/sso"
        , **cookie_extra
    )
    token_data, raw_refresh_token = TelegramAuthService.complete_oidc_sso(
        session        = session
        , code         = payload.code
        , state        = payload.state
        , cookie_token = cookie_token
        , is_mobile    = mobile
        , ip_address   = ip_address
        , user_agent   = user_agent
    )
    if not mobile and token_data.csrf_token:
        _set_auth_cookies(
            response        = response
            , refresh_token = raw_refresh_token
            , csrf_token    = token_data.csrf_token
        )
    return IResponseBase(data = token_data, message = "Login successful")


class TelegramMiniAppBody(BaseModel):
    init_data : str = Field(..., min_length = 10, max_length = 8192)


@router.post(
    "/telegram/miniapp"
    , response_model = IResponseBase[dict]
    , summary        = "Zero-click Telegram Mini App authentication via signed initData"
)
def telegram_miniapp_login(
    payload    : TelegramMiniAppBody
    , request  : Request
    , response : Response
    , session  : Session = Depends(getSession)
):
    mobile     = is_mobile_client(request)
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    result, raw_refresh_token, csrf_token = TelegramAuthService.authenticate_miniapp(
        session      = session
        , init_data  = payload.init_data
        , is_mobile  = mobile
        , ip_address = ip_address
        , user_agent = user_agent
    )
    if result.get("linked") and not mobile and raw_refresh_token and csrf_token:
        _set_auth_cookies(
            response        = response
            , refresh_token = raw_refresh_token
            , csrf_token    = csrf_token
        )
    return IResponseBase(
        data      = result
        , message = "Login successful" if result.get("linked") else "Telegram account not linked yet"
    )
