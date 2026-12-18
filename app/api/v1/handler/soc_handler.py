from typing import Optional
from uuid   import UUID

from fastapi        import APIRouter, Depends, Query
from pydantic       import BaseModel
from sqlalchemy.orm import Session

from app.api.deps.auth_deps  import require_roles
from app.core.db             import getSession
from app.core.enum           import ROLE_CODE_ENUM
from app.models.data_model   import USER_MODEL
from app.schemas.base_schema import IResponseBase
from app.services.soc_service import SocService

router = APIRouter()
_require_super_admin = require_roles([ROLE_CODE_ENUM.SUPER_ADMIN.value])


class RateLimitResetRequest(BaseModel):
    limiter   : Optional[str] = None   # "login" | "register" | None (all)
    key       : Optional[str] = None
    reset_all : bool          = False


@router.get(
    "/overview"
    , response_model = IResponseBase[dict]
    , summary        = "SOC security overview KPIs and top suspicious IPs (SUPER_ADMIN only)"
)
def soc_overview(
    hours          : int        = Query(24, ge = 1, le = 720)
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    return IResponseBase(data = SocService.get_overview(session, hours = hours))


@router.get(
    "/rate-limits"
    , response_model = IResponseBase[list]
    , summary        = "List live rate-limited & tracked keys (SUPER_ADMIN only)"
)
def soc_list_rate_limits(
    current_user : USER_MODEL = Depends(_require_super_admin)
):
    return IResponseBase(data = SocService.list_rate_limits())


@router.post(
    "/rate-limits/reset"
    , response_model = IResponseBase[dict]
    , summary        = "Reset one or all rate-limit keys (SUPER_ADMIN only)"
)
def soc_reset_rate_limit(
    payload        : RateLimitResetRequest
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    res = SocService.reset_rate_limit(
        limiter     = payload.limiter
        , key       = payload.key
        , reset_all = payload.reset_all
        , actor     = current_user.username
    )
    return IResponseBase(data = res, message = "Rate limit reset")


@router.get(
    "/suspicious-requests"
    , response_model = IResponseBase[dict]
    , summary        = "List suspicious HTTP requests from track.system_log (SUPER_ADMIN only)"
)
def soc_suspicious_requests(
    hours          : int           = Query(24, ge = 1, le = 720)
    , category     : Optional[str] = Query(None, description = "401 | 403 | 429 | 5xx | probe")
    , ip           : Optional[str] = Query(None)
    , search       : Optional[str] = Query(None)
    , limit        : int           = Query(50, ge = 1, le = 200)
    , offset       : int           = Query(0, ge = 0)
    , session      : Session       = Depends(getSession)
    , current_user : USER_MODEL    = Depends(_require_super_admin)
):
    items, total = SocService.list_suspicious_requests(
        session
        , hours    = hours
        , category = category
        , ip       = ip
        , search   = search
        , limit    = limit
        , offset   = offset
    )
    return IResponseBase(data = {"items": items, "total": total}, total = total)


@router.get(
    "/auth-alerts"
    , response_model = IResponseBase[dict]
    , summary        = "List failed logins and auth security alerts (SUPER_ADMIN only)"
)
def soc_auth_alerts(
    hours          : int           = Query(24, ge = 1, le = 720)
    , event_status : Optional[str] = Query(None, description = "FAILED | ALERT | SUCCESS")
    , search       : Optional[str] = Query(None)
    , limit        : int           = Query(50, ge = 1, le = 200)
    , offset       : int           = Query(0, ge = 0)
    , session      : Session       = Depends(getSession)
    , current_user : USER_MODEL    = Depends(_require_super_admin)
):
    items, total = SocService.list_auth_alerts(
        session
        , hours         = hours
        , status_filter = event_status
        , search        = search
        , limit         = limit
        , offset        = offset
    )
    return IResponseBase(data = {"items": items, "total": total}, total = total)


@router.get(
    "/sessions"
    , response_model = IResponseBase[list]
    , summary        = "List active logged-in user sessions (SUPER_ADMIN only)"
)
def soc_list_sessions(
    search         : Optional[str] = Query(None)
    , limit        : int           = Query(100, ge = 1, le = 200)
    , session      : Session       = Depends(getSession)
    , current_user : USER_MODEL    = Depends(_require_super_admin)
):
    return IResponseBase(data = SocService.list_active_sessions(session, search = search, limit = limit))


@router.post(
    "/sessions/{token_id}/revoke"
    , response_model = IResponseBase[dict]
    , summary        = "Revoke an active session family (SUPER_ADMIN only)"
)
def soc_revoke_session(
    token_id       : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(_require_super_admin)
):
    res = SocService.revoke_session(session, token_id, current_user.username)
    return IResponseBase(data = res, message = "Session revoked")
