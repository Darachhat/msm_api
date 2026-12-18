from typing import List, Optional
from uuid   import UUID

from fastapi        import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps.auth_deps            import get_auth_context
from app.core.db                       import getSession
from app.middleware.types              import AuthContext
from app.schemas.base_schema           import IResponseBase
from app.schemas.notification_schema   import NotificationResponse
from app.services.notification_service import NotificationService

router = APIRouter()


@router.get(
    ""
    , response_model = IResponseBase[dict]
    , summary        = "List recent activity notifications"
)
def list_notifications(
    action    : Optional[str] = Query(None, description = "ADD | UPDATE | DELETE | AUTO_ASSIGN")
    , limit   : int           = Query(30, ge = 1, le = 100)
    , offset  : int           = Query(0, ge = 0)
    , session : Session       = Depends(getSession)
    , auth    : AuthContext   = Depends(get_auth_context)
):
    rows, total, unread_count = NotificationService.list_notifications(
        session
        , action    = action
        , limit     = limit
        , offset    = offset
        , username  = auth.username
        , role_code = auth.role_code
    )
    return IResponseBase(
        data    = {
            "items": [NotificationResponse.model_validate(r).model_dump() for r in rows],
            "unread_count": unread_count,
        }
        , total = total
    )


@router.post(
    "/{notification_id}/read"
    , response_model = IResponseBase[dict]
    , summary        = "Mark one notification as read"
)
def mark_notification_read(
    notification_id : UUID
    , session       : Session     = Depends(getSession)
    , auth          : AuthContext = Depends(get_auth_context)
):
    NotificationService.mark_read(session, notification_id, username = auth.username, role_code = auth.role_code)
    return IResponseBase(data = {"id": str(notification_id), "is_read": True})


@router.post(
    "/read-all"
    , response_model = IResponseBase[dict]
    , summary        = "Mark all notifications as read"
)
def mark_all_notifications_read(
    session : Session     = Depends(getSession)
    , auth  : AuthContext = Depends(get_auth_context)
):
    count = NotificationService.mark_all_read(session, username = auth.username, role_code = auth.role_code)
    return IResponseBase(data = {"marked": count})
