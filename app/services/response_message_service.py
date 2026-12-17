import re
import time
from typing import Dict, List, Optional, Tuple

from app.core.db                import getStaticSession
from app.core.enum              import STATUS_CODE_ENUM
from app.core.log               import logger
from app.models.base_data_model import RESPONSE_MESSAGE_MODEL

_CACHE_TTL = 300  # seconds


class ResponseMessageService:
    """In-memory cached lookup of DB-stored response codes & Khmer/English translations."""

    _rows             : List[dict]         = []
    _by_code          : Dict[str, dict]    = {}
    _cache_expires_at : float              = 0.0


    @classmethod
    def invalidate_cache(cls) -> None:
        cls._rows             = []
        cls._by_code          = {}
        cls._cache_expires_at = 0.0


    @classmethod
    def _ensure_cache(cls) -> None:
        now = time.monotonic()
        if cls._rows and now < cls._cache_expires_at:
            return
        try:
            session = getStaticSession()
            try:
                db_rows = (
                    session.query(RESPONSE_MESSAGE_MODEL)
                    .filter(
                        RESPONSE_MESSAGE_MODEL.status_code == STATUS_CODE_ENUM.ACTIVE.value
                        , RESPONSE_MESSAGE_MODEL.deleted_datetime.is_(None)
                    )
                    .all()
                )
                items: List[dict] = []
                by_code: Dict[str, dict] = {}
                for r in db_rows:
                    compiled = None
                    if r.match_pattern:
                        try:
                            compiled = re.compile(r.match_pattern, re.IGNORECASE)
                        except re.error:
                            compiled = None
                    entry = {
                        "code"         : r.code
                        , "http_status": r.http_status
                        , "level"      : r.level or "error"
                        , "message_km" : r.message_km
                        , "message_en" : r.message_en
                        , "regex"      : compiled
                    }
                    items.append(entry)
                    by_code[r.code] = entry
                cls._rows             = items
                cls._by_code          = by_code
                cls._cache_expires_at = now + _CACHE_TTL
            finally:
                session.close()
        except Exception as exc:
            logger.warn(f"ResponseMessageService._ensure_cache: failed ({exc})")
            cls._cache_expires_at = now + 30  # brief backoff so errors don't hammer DB


    @staticmethod
    def parse_lang(accept_language: Optional[str]) -> str:
        val = (accept_language or "").strip().lower()
        if val.startswith("en"):
            return "en"
        return "km"


    @staticmethod
    def _format_template(template: str, raw_detail: str) -> str:
        if "{seconds}" in template:
            m = re.search(r"(\d+)\s*seconds?", raw_detail, re.IGNORECASE)
            if m:
                template = template.replace("{seconds}", m.group(1))
        return template


    @classmethod
    def resolve_code(
        cls
        , code     : str
        , lang     : str = "km"
        , fallback : str = ""
        , raw_detail : str = ""
    ) -> Tuple[str, str, str]:
        """Return (code, level, localized_message) for a known response code."""
        cls._ensure_cache()
        entry = cls._by_code.get(code)
        if not entry:
            return code, "error", fallback or code
        msg = entry["message_en"] if lang == "en" else entry["message_km"]
        return entry["code"], entry["level"], cls._format_template(msg, raw_detail)


    @classmethod
    def resolve_error(
        cls
        , detail      : str
        , http_status : int
        , lang        : str = "km"
    ) -> Tuple[Optional[str], str, str]:
        """Match an HTTPException detail string against DB response_message rules."""
        cls._ensure_cache()
        clean = str(detail or "").strip()

        # 1. Exact code match (allows services to raise HTTPException(detail="PATIENT_DISCHARGED"))
        if clean in cls._by_code:
            entry = cls._by_code[clean]
            msg   = entry["message_en"] if lang == "en" else entry["message_km"]
            return entry["code"], entry["level"], msg

        # 2. Pattern match against cached DB rules
        for entry in cls._rows:
            rx = entry["regex"]
            if rx and rx.search(clean):
                msg = entry["message_en"] if lang == "en" else entry["message_km"]
                return entry["code"], entry["level"], cls._format_template(msg, clean)

        default_level = "error" if http_status >= 500 else "warning"
        return None, default_level, clean
