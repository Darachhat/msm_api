from datetime import datetime
from typing   import List, Optional
from uuid     import UUID

from pydantic import BaseModel, ConfigDict


class NotificationResponse(BaseModel):
    id               : UUID
    action           : str
    entity_type      : str
    entity_id        : Optional[UUID] = None
    title            : str
    title_kh         : str
    message          : Optional[str]  = None
    message_kh       : Optional[str]  = None
    actor_username   : Optional[str]  = None
    is_read          : bool           = False
    created_datetime : datetime

    model_config = ConfigDict(from_attributes = True)


class NotificationListResponse(BaseModel):
    items        : List[NotificationResponse]
    unread_count : int
