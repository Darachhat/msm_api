from typing import List, Optional

from sqlalchemy import or_

from app.models.base_data_model import MEDICINE_MODEL

# Old front-end name kept as an alias for the TABLET category.
_ALIASES = {"PILL": "TABLET"}


def tab_codes(tabs: Optional[str]) -> List[str]:
    """Comma-separated tabs (medicine category codes) -> normalized category codes."""
    if not tabs:
        return []
    codes = [t.strip().upper() for t in tabs.split(",") if t.strip()]
    return [_ALIASES.get(c, c) for c in codes]


def tab_condition(tabs: Optional[str]):
    """SQLAlchemy condition matching medicines whose category is in `tabs`, or None when no tabs."""
    codes = tab_codes(tabs)
    if not codes:
        return None
    if "NARCOTIC" in codes:
        return or_(MEDICINE_MODEL.category_code.in_(codes), MEDICINE_MODEL.is_narcotic.is_(True))
    return MEDICINE_MODEL.category_code.in_(codes)


def apply_tabs(query, tabs: Optional[str]):
    cond = tab_condition(tabs)
    return query if cond is None else query.filter(cond)
