from typing import List, Optional, Tuple
from uuid   import UUID

from sqlalchemy.orm import Session

from app.core.constants    import utc_now_naive
from app.models.data_model import NOTIFICATION_MODEL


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
        return row

    @staticmethod
    def list_notifications(
        session  : Session
        , action : Optional[str] = None
        , limit  : int           = 30
        , offset : int           = 0
    ) -> Tuple[List[NOTIFICATION_MODEL], int, int]:
        query = session.query(NOTIFICATION_MODEL)
        if action:
            query = query.filter(NOTIFICATION_MODEL.action == action.strip().upper())
        total        = query.count()
        unread_count = session.query(NOTIFICATION_MODEL).filter(NOTIFICATION_MODEL.is_read.is_(False)).count()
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

    @staticmethod
    def mark_read(session: Session, notification_id: UUID) -> None:
        row = session.query(NOTIFICATION_MODEL).filter(NOTIFICATION_MODEL.id == notification_id).first()
        if row and not row.is_read:
            row.is_read = True
            session.commit()

    @staticmethod
    def mark_all_read(session: Session) -> int:
        updated = (
            session.query(NOTIFICATION_MODEL)
            .filter(NOTIFICATION_MODEL.is_read.is_(False))
            .update({NOTIFICATION_MODEL.is_read: True}, synchronize_session = False)
        )
        session.commit()
        return updated
