from concurrent.futures import ThreadPoolExecutor
from datetime           import datetime, timedelta, timezone
import html
import re
from typing             import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import httpx
from fastapi        import HTTPException, status
from sqlalchemy.orm import Session

from app.core.db                import Session as SessionFactory
from app.core.log               import logger
from app.core.security          import decrypt_secret
from app.models.base_data_model import TELEGRAM_CONFIG_MODEL, TELEGRAM_TOPIC_MODEL

TELEGRAM_API_BASE = "https://api.telegram.org"
ICT_TZ            = timezone(timedelta(hours = 7))

# Centralized one-for-all <pre> template (header + divider + dynamic body all inside <pre>).
DEFAULT_PRE_TEMPLATE = (
    "{icon} [{level}] {title}\n"
    "{group} · {time}\n"
    "────────────────────────────────────\n"
    "{body}"
)

LEVEL_ICONS: Dict[str, str] = {
    "INFO"      : "ℹ️"
    , "SUCCESS" : "✅"
    , "WARNING" : "⚠️"
    , "ERROR"   : "🚨"
    , "CRITICAL": "🔴"
}

TOPIC_DEFAULT_ICONS: Dict[str, str] = {
    "SOC_ALERTS"      : "🔐"
    , "STOCK_ALERTS"  : "💊"
    , "USAGE_ACTIVITY": "🏥"
    , "REPORTS"       : "📊"
    , "AUTH_AUDIT"    : "👤"
    , "SYSTEM_ERRORS" : "⚙️"
}

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_EXECUTOR       = ThreadPoolExecutor(max_workers = 2, thread_name_prefix = "tg-notify")


def _now_ict_str() -> str:
    return datetime.now(ICT_TZ).strftime("%d/%m/%Y %H:%M:%S ICT")


def _format_kv_block(fields: Optional[Mapping[str, Any]]) -> List[str]:
    if not fields:
        return []
    items: List[Tuple[str, str]] = []
    for k, v in fields.items():
        if v is None:
            continue
        val = str(v).strip()
        if not val:
            continue
        items.append((str(k).strip(), val))
    if not items:
        return []
    pad = min(max(len(k) for k, _ in items), 18)
    lines: List[str] = []
    for k, v in items:
        if "\n" in v:
            sub = v.splitlines()
            lines.append(f"{k.ljust(pad)} : {sub[0]}")
            indent = " " * (pad + 3)
            for extra in sub[1:]:
                lines.append(f"{indent}{extra}")
        else:
            lines.append(f"{k.ljust(pad)} : {v}")
    return lines


def _format_table_block(
    headers : Optional[Sequence[str]]
    , rows  : Optional[Iterable[Sequence[Any]]]
) -> List[str]:
    row_list = [[str(cell) for cell in r] for r in (rows or [])]
    if not row_list:
        return []
    header_list = [str(h) for h in headers] if headers else []
    col_count   = max(len(header_list), max(len(r) for r in row_list))
    widths      = [0] * col_count
    for r in ([header_list] if header_list else []) + row_list:
        for i, cell in enumerate(r):
            widths[i] = min(max(widths[i], len(cell)), 24)

    def _fmt_row(r: Sequence[str]) -> str:
        parts = []
        for i in range(col_count):
            cell = r[i] if i < len(r) else ""
            if len(cell) > 24:
                cell = cell[:21] + "..."
            parts.append(cell.ljust(widths[i]))
        return " | ".join(parts).rstrip()

    lines: List[str] = []
    if header_list:
        lines.append(_fmt_row(header_list))
        lines.append("-+-".join("-" * w for w in widths))
    for r in row_list[:20]:
        lines.append(_fmt_row(r))
    if len(row_list) > 20:
        lines.append(f"... (+{len(row_list) - 20} more)")
    return lines


def render_pre_card(
    title          : str
    , level        : str                            = "INFO"
    , fields       : Optional[Mapping[str, Any]]    = None
    , summary      : Optional[str]                  = None
    , table_headers: Optional[Sequence[str]]        = None
    , table_rows   : Optional[Iterable[Sequence[Any]]] = None
    , event_key    : str                            = ""
    , topic_name   : str                            = ""
    , group_title  : str                            = "KSFH & MSM Integration"
    , actor        : Optional[str]                  = None
    , icon         : Optional[str]                  = None
    , template     : Optional[str]                  = None
    , wrap_html    : bool                           = True
) -> str:
    """Render a centralized, dynamic <pre> card with header, divider, key-value fields, and optional table."""
    lvl = (level or "INFO").strip().upper()
    chosen_icon = icon or LEVEL_ICONS.get(lvl) or TOPIC_DEFAULT_ICONS.get(event_key, "📌")

    body_parts: List[str] = []
    if summary:
        body_parts.append(str(summary).strip())
    kv_lines = _format_kv_block(fields)
    if kv_lines:
        if body_parts:
            body_parts.append("")
        body_parts.extend(kv_lines)
    tbl_lines = _format_table_block(table_headers, table_rows)
    if tbl_lines:
        if body_parts:
            body_parts.append("")
        body_parts.extend(tbl_lines)

    body_text = "\n".join(body_parts) if body_parts else "(no details)"
    tpl       = (template or "").strip() or DEFAULT_PRE_TEMPLATE

    ctx = {
        "icon"        : chosen_icon
        , "level"     : lvl
        , "title"     : (title or topic_name or event_key or "MSM Notification").strip()
        , "topic_name": (topic_name or event_key or "").strip()
        , "event_key" : (event_key or "").strip()
        , "group"     : (group_title or "KSFH & MSM Integration").strip()
        , "time"      : _now_ict_str()
        , "actor"     : f"@{actor}" if actor and not str(actor).startswith("@") else (actor or "SYSTEM")
        , "summary"   : (summary or "").strip()
        , "body"      : body_text
    }

    rendered = _PLACEHOLDER_RE.sub(lambda m: ctx.get(m.group(1), m.group(0)), tpl).strip()
    if len(rendered) > 3900:
        rendered = rendered[:3885] + "\n... (truncated)"
    if not wrap_html:
        return rendered
    return f"<pre>{html.escape(rendered)}</pre>"


class TelegramMessenger:
    """Centralized, dynamic, non-blocking Telegram Supergroup <pre> notification dispatcher."""

    @staticmethod
    def _post_send_message(bot_token: str, payload: Dict[str, Any], raise_on_error: bool = False) -> bool:
        url = f"{TELEGRAM_API_BASE}/bot{bot_token}/sendMessage"
        try:
            with httpx.Client(timeout = 10.0) as client:
                resp = client.post(url, json = payload)
            data = resp.json()
        except Exception as exc:
            logger.warn("TelegramMessenger._post_send_message failed", f"error: {exc}")
            if raise_on_error:
                raise HTTPException(
                    status_code = status.HTTP_502_BAD_GATEWAY
                    , detail    = "Unable to reach Telegram API (sendMessage)."
                )
            return False

        if not data.get("ok"):
            desc = data.get("description") or "Telegram API returned an error."
            logger.warn("TelegramMessenger._post_send_message not ok", f"desc: {desc}")
            if raise_on_error:
                raise HTTPException(status_code = status.HTTP_502_BAD_GATEWAY, detail = desc)
            return False
        return True

    @classmethod
    def _send_with_session(
        cls
        , session       : Session
        , event_key     : str
        , title         : str
        , level         : str                             = "INFO"
        , fields        : Optional[Mapping[str, Any]]     = None
        , summary       : Optional[str]                   = None
        , table_headers : Optional[Sequence[str]]         = None
        , table_rows    : Optional[Iterable[Sequence[Any]]] = None
        , actor         : Optional[str]                   = None
        , icon          : Optional[str]                   = None
        , force_test    : bool                            = False
    ) -> bool:
        cfg = (
            session.query(TELEGRAM_CONFIG_MODEL)
            .filter(
                TELEGRAM_CONFIG_MODEL.code == "DEFAULT"
                , TELEGRAM_CONFIG_MODEL.deleted_datetime.is_(None)
            )
            .first()
        )
        token = None
        if cfg and cfg.bot_token_enc:
            try:
                token = decrypt_secret(cfg.bot_token_enc)
            except Exception:
                token = None

        if not cfg or not token or not cfg.supergroup_chat_id:
            if force_test:
                raise HTTPException(
                    status_code = status.HTTP_400_BAD_REQUEST
                    , detail    = "Configure Bot Token and Supergroup Chat ID first."
                )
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

        effective_template = (topic.message_template or "").strip() or (cfg.default_template or "").strip() or DEFAULT_PRE_TEMPLATE
        html_text = render_pre_card(
            title           = title
            , level         = level
            , fields        = fields
            , summary       = summary
            , table_headers = table_headers
            , table_rows    = table_rows
            , event_key     = event_key
            , topic_name    = topic.name_en or topic.name_km
            , group_title   = cfg.supergroup_title or "KSFH & MSM Integration"
            , actor         = actor
            , icon          = icon
            , template      = effective_template
            , wrap_html     = True
        )

        payload: Dict[str, Any] = {
            "chat_id"     : cfg.supergroup_chat_id
            , "parse_mode": "HTML"
            , "text"      : html_text
        }
        if topic.thread_id:
            payload["message_thread_id"] = topic.thread_id

        return cls._post_send_message(token, payload, raise_on_error = force_test)

    @classmethod
    def _bg_worker(cls, kwargs: Dict[str, Any]) -> None:
        db = SessionFactory()
        try:
            cls._send_with_session(db, **kwargs)
        except Exception as exc:
            logger.warn("TelegramMessenger background notify error", f"error: {exc}")
        finally:
            db.close()

    @classmethod
    def notify(
        cls
        , event_key     : str
        , title         : str
        , level         : str                             = "INFO"
        , fields        : Optional[Mapping[str, Any]]     = None
        , summary       : Optional[str]                   = None
        , table_headers : Optional[Sequence[str]]         = None
        , table_rows    : Optional[Iterable[Sequence[Any]]] = None
        , actor         : Optional[str]                   = None
        , icon          : Optional[str]                   = None
        , session       : Optional[Session]               = None
        , async_send    : bool                            = True
        , force_test    : bool                            = False
    ) -> bool:
        """Centralized one-for-all entry point for sending dynamic <pre> messages to a Supergroup topic."""
        kwargs = {
            "event_key"      : event_key
            , "title"        : title
            , "level"        : level
            , "fields"       : dict(fields) if fields else None
            , "summary"      : summary
            , "table_headers": list(table_headers) if table_headers else None
            , "table_rows"   : [list(r) for r in table_rows] if table_rows else None
            , "actor"        : actor
            , "icon"         : icon
            , "force_test"   : force_test
        }
        if async_send and not force_test:
            try:
                _EXECUTOR.submit(cls._bg_worker, kwargs)
                return True
            except Exception as exc:
                logger.warn("TelegramMessenger executor submit failed", f"error: {exc}")
                return False

        if session is not None:
            return cls._send_with_session(session, **kwargs)

        db = SessionFactory()
        try:
            return cls._send_with_session(db, **kwargs)
        finally:
            db.close()
