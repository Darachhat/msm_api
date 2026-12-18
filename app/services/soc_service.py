from datetime import timedelta
from typing   import Any, Dict, List, Optional, Tuple
from uuid     import UUID

from fastapi        import HTTPException, status
from sqlalchemy     import case, func, or_
from sqlalchemy.orm import Session

from app.core.constants         import utc_now_naive
from app.core.log               import logger
from app.core.rate_limiter      import login_rate_limiter, register_rate_limiter
from app.models.data_model      import REFRESH_TOKEN_MODEL, USER_MODEL
from app.models.track_model     import AUTH_AUDIT_LOG_MODEL, SYSTEM_LOG_MODEL
from app.services.notification_service import NotificationService


PROBE_PATTERNS = (
    "%.env%"
    , "%wp-login%"
    , "%wp-admin%"
    , "%wp-content%"
    , "%phpmyadmin%"
    , "%xmlrpc%"
    , "%../%"
    , "%etc/passwd%"
    , "%<script%"
    , "%union%select%"
    , "%.git/%"
    , "%actuator%"
    , "%cgi-bin%"
)


class SocService:
    """Security Operations Center (SOC) — SUPER_ADMIN monitoring & response tools."""

    @staticmethod
    def _probe_condition():
        return or_(*[SYSTEM_LOG_MODEL.request_endpoint.ilike(p) for p in PROBE_PATTERNS])

    @classmethod
    def _suspicious_condition(cls):
        return or_(
            SYSTEM_LOG_MODEL.response_code.in_((401, 403, 429))
            , SYSTEM_LOG_MODEL.response_code >= 500
            , cls._probe_condition()
        )

    @staticmethod
    def list_rate_limits() -> List[dict]:
        items = login_rate_limiter.snapshot("login") + register_rate_limiter.snapshot("register")
        items.sort(key = lambda x: (not x["is_limited"], -x["attempts"], -x["retry_after_seconds"]))
        return items

    @staticmethod
    def reset_rate_limit(
        limiter     : Optional[str] = None
        , key       : Optional[str] = None
        , reset_all : bool          = False
        , actor     : str           = "SUPER_ADMIN"
    ) -> dict:
        cleared = 0
        if reset_all:
            if not limiter or limiter == "login":
                cleared += login_rate_limiter.reset_all()
            if not limiter or limiter == "register":
                cleared += register_rate_limiter.reset_all()
            logger.info("SocService.reset_rate_limit: reset_all", f"limiter: {limiter or 'all'}", f"cleared: {cleared}", f"actor: {actor}")
            return {"cleared": cleared, "reset_all": True}

        if not key:
            raise HTTPException(status_code = status.HTTP_400_BAD_REQUEST, detail = "Rate-limit key is required.")

        target_limiter = (limiter or "login").strip().lower()
        if target_limiter == "register":
            cleared = 1 if register_rate_limiter.reset(key) else 0
        else:
            cleared = 1 if login_rate_limiter.reset(key) else 0
        logger.info("SocService.reset_rate_limit: single", f"limiter: {target_limiter}", f"key: {key}", f"cleared: {cleared}", f"actor: {actor}")
        return {"cleared": cleared, "key": key, "limiter": target_limiter}

    @classmethod
    def get_overview(cls, session: Session, hours: int = 24) -> dict:
        now   = utc_now_naive()
        since = now - timedelta(hours = hours)

        rl_items      = cls.list_rate_limits()
        locked_count  = sum(1 for x in rl_items if x["is_limited"])
        tracked_count = len(rl_items)

        failed_logins = (
            session.query(func.count(AUTH_AUDIT_LOG_MODEL.id))
            .filter(
                AUTH_AUDIT_LOG_MODEL.created_datetime >= since
                , AUTH_AUDIT_LOG_MODEL.event_status.in_(("FAILED", "ALERT"))
            )
            .scalar()
            or 0
        )

        suspicious_count = (
            session.query(func.count(SYSTEM_LOG_MODEL.id))
            .filter(
                SYSTEM_LOG_MODEL.requested_datetime >= since
                , cls._suspicious_condition()
            )
            .scalar()
            or 0
        )

        active_sessions = (
            session.query(func.count(REFRESH_TOKEN_MODEL.id))
            .filter(
                REFRESH_TOKEN_MODEL.revoked.is_(False)
                , REFRESH_TOKEN_MODEL.expires_at > now
                , REFRESH_TOKEN_MODEL.deleted_datetime.is_(None)
            )
            .scalar()
            or 0
        )

        # Top suspicious IPs in window
        top_ip_rows = (
            session.query(
                SYSTEM_LOG_MODEL.client_ip.label("ip")
                , func.count(SYSTEM_LOG_MODEL.id).label("total")
                , func.sum(case((SYSTEM_LOG_MODEL.response_code == 401, 1), else_ = 0)).label("c401")
                , func.sum(case((SYSTEM_LOG_MODEL.response_code == 403, 1), else_ = 0)).label("c403")
                , func.sum(case((SYSTEM_LOG_MODEL.response_code == 429, 1), else_ = 0)).label("c429")
                , func.sum(case((SYSTEM_LOG_MODEL.response_code >= 500, 1), else_ = 0)).label("c5xx")
                , func.max(SYSTEM_LOG_MODEL.requested_datetime).label("last_seen")
            )
            .filter(
                SYSTEM_LOG_MODEL.requested_datetime >= since
                , SYSTEM_LOG_MODEL.client_ip.isnot(None)
                , cls._suspicious_condition()
            )
            .group_by(SYSTEM_LOG_MODEL.client_ip)
            .order_by(func.count(SYSTEM_LOG_MODEL.id).desc())
            .limit(10)
            .all()
        )

        top_ips = [
            {
                "ip"        : r.ip
                , "total"   : int(r.total or 0)
                , "c401"    : int(r.c401 or 0)
                , "c403"    : int(r.c403 or 0)
                , "c429"    : int(r.c429 or 0)
                , "c5xx"    : int(r.c5xx or 0)
                , "last_seen": r.last_seen.isoformat() if r.last_seen else None
            }
            for r in top_ip_rows
        ]

        return {
            "hours"                : hours
            , "locked_rate_limits" : locked_count
            , "tracked_rate_limits": tracked_count
            , "failed_logins"      : int(failed_logins)
            , "suspicious_requests": int(suspicious_count)
            , "active_sessions"    : int(active_sessions)
            , "top_suspicious_ips" : top_ips
        }

    @classmethod
    def list_suspicious_requests(
        cls
        , session    : Session
        , hours      : int           = 24
        , category   : Optional[str] = None
        , ip         : Optional[str] = None
        , search     : Optional[str] = None
        , limit      : int           = 50
        , offset     : int           = 0
    ) -> Tuple[List[dict], int]:
        since = utc_now_naive() - timedelta(hours = hours)
        query = session.query(SYSTEM_LOG_MODEL).filter(SYSTEM_LOG_MODEL.requested_datetime >= since)

        cat = (category or "").strip().lower()
        if cat == "401":
            query = query.filter(SYSTEM_LOG_MODEL.response_code == 401)
        elif cat == "403":
            query = query.filter(SYSTEM_LOG_MODEL.response_code == 403)
        elif cat == "429":
            query = query.filter(SYSTEM_LOG_MODEL.response_code == 429)
        elif cat == "5xx":
            query = query.filter(SYSTEM_LOG_MODEL.response_code >= 500)
        elif cat == "probe":
            query = query.filter(cls._probe_condition())
        else:
            query = query.filter(cls._suspicious_condition())

        if ip:
            query = query.filter(SYSTEM_LOG_MODEL.client_ip.ilike(f"%{ip.strip()}%"))
        if search:
            kw = f"%{search.strip()}%"
            query = query.filter(
                or_(
                    SYSTEM_LOG_MODEL.request_endpoint.ilike(kw)
                    , SYSTEM_LOG_MODEL.client_ip.ilike(kw)
                    , SYSTEM_LOG_MODEL.request_user_agent.ilike(kw)
                    , SYSTEM_LOG_MODEL.client_log_id.ilike(kw)
                )
            )

        total = query.count()
        rows  = (
            query.order_by(SYSTEM_LOG_MODEL.requested_datetime.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        items = [
            {
                "id"                : str(r.id)
                , "trace_id"        : r.client_log_id
                , "method"          : r.request_method
                , "endpoint"        : r.request_endpoint
                , "client_ip"       : r.client_ip
                , "user_agent"      : r.request_user_agent
                , "response_code"   : r.response_code
                , "duration_ms"     : round(float(r.response_duration) * 1000, 1) if r.response_duration is not None else None
                , "requested_at"    : r.requested_datetime.isoformat() if r.requested_datetime else None
                , "request_headers" : r.request_headers
                , "request_body"    : r.request_body
                , "response_body"   : r.response_body
            }
            for r in rows
        ]
        return items, total

    @staticmethod
    def list_auth_alerts(
        session         : Session
        , hours         : int           = 24
        , status_filter : Optional[str] = None
        , search        : Optional[str] = None
        , limit         : int           = 50
        , offset        : int           = 0
    ) -> Tuple[List[dict], int]:
        since = utc_now_naive() - timedelta(hours = hours)
        query = session.query(AUTH_AUDIT_LOG_MODEL).filter(AUTH_AUDIT_LOG_MODEL.created_datetime >= since)
        if status_filter and status_filter.strip().upper() in ("FAILED", "ALERT", "SUCCESS"):
            query = query.filter(AUTH_AUDIT_LOG_MODEL.event_status == status_filter.strip().upper())
        else:
            query = query.filter(AUTH_AUDIT_LOG_MODEL.event_status.in_(("FAILED", "ALERT")))

        if search:
            kw = f"%{search.strip()}%"
            query = query.filter(
                or_(
                    AUTH_AUDIT_LOG_MODEL.username.ilike(kw)
                    , AUTH_AUDIT_LOG_MODEL.ip_address.ilike(kw)
                    , AUTH_AUDIT_LOG_MODEL.detail.ilike(kw)
                    , AUTH_AUDIT_LOG_MODEL.event_type.ilike(kw)
                )
            )

        total = query.count()
        rows  = (
            query.order_by(AUTH_AUDIT_LOG_MODEL.created_datetime.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        items = [
            {
                "id"           : str(r.id)
                , "username"   : r.username
                , "event_type" : r.event_type
                , "event_status": r.event_status
                , "ip_address" : r.ip_address
                , "user_agent" : r.user_agent
                , "detail"     : r.detail
                , "created_at" : r.created_datetime.isoformat() if r.created_datetime else None
            }
            for r in rows
        ]
        return items, total

    @staticmethod
    def list_active_sessions(
        session  : Session
        , search : Optional[str] = None
        , limit  : int           = 100
    ) -> List[dict]:
        now   = utc_now_naive()
        query = (
            session.query(REFRESH_TOKEN_MODEL, USER_MODEL)
            .join(USER_MODEL, REFRESH_TOKEN_MODEL.user_id == USER_MODEL.id)
            .filter(
                REFRESH_TOKEN_MODEL.revoked.is_(False)
                , REFRESH_TOKEN_MODEL.expires_at > now
                , REFRESH_TOKEN_MODEL.deleted_datetime.is_(None)
            )
        )
        if search:
            kw = f"%{search.strip()}%"
            query = query.filter(
                or_(
                    USER_MODEL.username.ilike(kw)
                    , USER_MODEL.full_name.ilike(kw)
                    , REFRESH_TOKEN_MODEL.ip_address.ilike(kw)
                )
            )
        rows = query.order_by(REFRESH_TOKEN_MODEL.created_datetime.desc()).limit(limit).all()
        return [
            {
                "id"               : str(tok.id)
                , "family_id"      : str(tok.family_id)
                , "user_id"        : str(usr.id)
                , "username"       : usr.username
                , "full_name"      : usr.full_name_kh or usr.full_name
                , "role_code"      : usr.role_code
                , "ip_address"     : tok.ip_address
                , "user_agent"     : tok.user_agent
                , "device_name"    : tok.device_name
                , "platform"       : tok.platform
                , "created_at"     : tok.created_datetime.isoformat() if tok.created_datetime else None
                , "last_used_at"   : tok.last_used_datetime.isoformat() if tok.last_used_datetime else None
                , "expires_at"     : tok.expires_at.isoformat() if tok.expires_at else None
            }
            for tok, usr in rows
        ]

    @staticmethod
    def revoke_session(session: Session, token_id: UUID, actor_username: str) -> dict:
        tok = (
            session.query(REFRESH_TOKEN_MODEL)
            .filter(
                REFRESH_TOKEN_MODEL.id == token_id
                , REFRESH_TOKEN_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        if not tok:
            raise HTTPException(status_code = status.HTTP_404_NOT_FOUND, detail = "Active session not found.")

        now = utc_now_naive()
        revoked_count = (
            session.query(REFRESH_TOKEN_MODEL)
            .filter(
                REFRESH_TOKEN_MODEL.family_id == tok.family_id
                , REFRESH_TOKEN_MODEL.revoked.is_(False)
            )
            .update(
                {
                    REFRESH_TOKEN_MODEL.revoked          : True
                    , REFRESH_TOKEN_MODEL.revoked_datetime: now
                    , REFRESH_TOKEN_MODEL.revoke_reason  : f"REVOKED_BY_SOC:{actor_username}"
                    , REFRESH_TOKEN_MODEL.updated_by     : actor_username
                    , REFRESH_TOKEN_MODEL.updated_datetime: now
                }
                , synchronize_session = False
            )
        )
        NotificationService.log(
            session
            , action         = "DELETE"
            , entity_type    = "SESSION"
            , entity_id      = tok.id
            , title          = f"SOC revoked session ({tok.ip_address or 'unknown IP'})"
            , title_kh       = f"SOC បានផ្តាច់សម័យប្រើប្រាស់ ({tok.ip_address or 'IP មិនស្គាល់'})"
            , actor_username = actor_username
        )
        session.commit()
        return {"id": str(token_id), "revoked": True, "family_tokens_revoked": revoked_count}
