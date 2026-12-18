from typing import List, Optional, Tuple
from uuid   import UUID

from sqlalchemy     import or_
from sqlalchemy.orm import Session

from app.core.constants             import utc_now_naive
from app.core.enum                  import is_admin_role
from app.models.data_model          import NOTIFICATION_MODEL
from app.services.telegram_messenger import TelegramMessenger


_ENTITY_TOPIC_MAP = {
    "STOCK"       : "STOCK_ALERTS"
    , "MEDICINE"  : "STOCK_ALERTS"
    , "DISPENSING": "USAGE_ACTIVITY"
    , "PATIENT"   : "USAGE_ACTIVITY"
    , "SESSION"   : "SOC_ALERTS"
    , "REPORT"    : "REPORTS"
    , "USER"      : "AUTH_AUDIT"
}

_ACTION_LEVEL_MAP = {
    "OUT_OF_STOCK": "WARNING"
    , "DELETE"    : "WARNING"
    , "AUTO_ASSIGN": "SUCCESS"
    , "ADD"       : "INFO"
    , "UPDATE"    : "INFO"
}


class NotificationService:
    """In-app activity notification log for ADD, UPDATE, DELETE, and AUTO_ASSIGN actions."""

    @staticmethod
    def log(
        session          : Session
        , action         : str
        , entity_type    : str
        , title          : str
        , title_kh       : str
        , message        : Optional[str]  = None
        , message_kh     : Optional[str]  = None
        , actor_username : Optional[str]  = None
        , entity_id      : Optional[UUID] = None
        , commit         : bool           = False
    ) -> NOTIFICATION_MODEL:
        row = NOTIFICATION_MODEL(
            action             = action
            , entity_type      = entity_type
            , entity_id        = entity_id
            , title            = title
            , title_kh         = title_kh
            , message          = message
            , message_kh       = message_kh
            , actor_username   = actor_username
            , is_read          = False
            , created_datetime = utc_now_naive()
        )
        session.add(row)
        if commit:
            session.commit()
            session.refresh(row)

        act_up    = (action or "").strip().upper()
        ent_up    = (entity_type or "").strip().upper()
        event_key = "STOCK_ALERTS" if act_up == "OUT_OF_STOCK" else (
            "USAGE_ACTIVITY" if act_up == "AUTO_ASSIGN" else _ENTITY_TOPIC_MAP.get(ent_up)
        )
        if event_key:
            TelegramMessenger.notify(
                event_key = event_key
                , title   = title_kh or title
                , level   = _ACTION_LEVEL_MAP.get(act_up, "INFO")
                , summary = message_kh or message
                , actor   = actor_username or "SYSTEM"
                , fields  = {
                    "Action"  : act_up
                    , "Module": ent_up
                    , "Actor" : f"@{actor_username}" if actor_username else "SYSTEM"
                    , "Detail": message or message_kh or title
                }
            )
        return row

    @staticmethod
    def _apply_visibility_scope(
        query
        , username  : Optional[str] = None
        , role_code : Optional[str] = None
    ):
        """ADMIN / SUPER_ADMIN see all notifications; other users see only their own actions + auto/system notices."""
        if is_admin_role(role_code):
            return query
        conditions = [
            NOTIFICATION_MODEL.action.in_(("AUTO_ASSIGN", "OUT_OF_STOCK"))
            , NOTIFICATION_MODEL.actor_username == "SYSTEM"
        ]
        if username:
            conditions.append(NOTIFICATION_MODEL.actor_username == username)
        return query.filter(or_(*conditions))

    @classmethod
    def list_notifications(
        cls
        , session   : Session
        , action    : Optional[str] = None
        , limit     : int           = 30
        , offset    : int           = 0
        , username  : Optional[str] = None
        , role_code : Optional[str] = None
    ) -> Tuple[List[NOTIFICATION_MODEL], int, int]:
        base_query = cls._apply_visibility_scope(session.query(NOTIFICATION_MODEL), username, role_code)
        query      = base_query
        if action:
            query = query.filter(NOTIFICATION_MODEL.action == action.strip().upper())
        total        = query.count()
        unread_count = base_query.filter(NOTIFICATION_MODEL.is_read.is_(False)).count()
        rows         = (
            query.order_by(NOTIFICATION_MODEL.created_datetime.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return rows, total, unread_count

    @staticmethod
    def has_recent(session: Session, action: str, since_utc) -> bool:
        return (
            session.query(NOTIFICATION_MODEL.id)
            .filter(
                NOTIFICATION_MODEL.action == action
                , NOTIFICATION_MODEL.created_datetime >= since_utc
            )
            .first()
            is not None
        )

    @classmethod
    def mark_read(
        cls
        , session         : Session
        , notification_id : UUID
        , username        : Optional[str] = None
        , role_code       : Optional[str] = None
    ) -> None:
        query = cls._apply_visibility_scope(session.query(NOTIFICATION_MODEL), username, role_code)
        row   = query.filter(NOTIFICATION_MODEL.id == notification_id).first()
        if row and not row.is_read:
            row.is_read = True
            session.commit()

    @classmethod
    def mark_all_read(
        cls
        , session   : Session
        , username  : Optional[str] = None
        , role_code : Optional[str] = None
    ) -> int:
        query   = cls._apply_visibility_scope(session.query(NOTIFICATION_MODEL), username, role_code)
        updated = (
            query.filter(NOTIFICATION_MODEL.is_read.is_(False))
            .update({NOTIFICATION_MODEL.is_read: True}, synchronize_session = False)
        )
        session.commit()
        return updated
