# 资料库只在显示边界对完整字段做投影，原始卡片、筛选值和导航键不变。
from src.integrations.preferences.game_text import game_source, CLONE_LABELS, catalog_field, game_value
from src.ui.common.game_text import game_text
from src.ui.common.enum_text import ui_enum_text
from src.ui.common.live_language import LiveCatalog, Rendered


def _entry_name(locale, formal_id, raw):
    # 一张卡可能表示怪物或副本，不根据名字猜测来源；同一 ID 冲突则保留原文。
    if not formal_id:
        return None
    names = {game_value(locale, table, (formal_id,), "name_zh", raw)
             for table in ("monster_catalog", "clone_activity")}
    names.discard(raw)
    return next(iter(names)) if len(names) == 1 else None


class _CatalogField(Rendered):
    def translated(self, catalog):
        return (_entry_name(game_source(catalog), self.formal_id, self.raw)
                or catalog_field(game_source(catalog), self.scope, self.raw) or ui_enum_text(catalog, self.raw))


def catalog_caption(catalog, value, scope="scene", *, formal_id=None):
    if not value or isinstance(value, Rendered):
        return value
    raw = str(value)
    if (formal_id, raw) in CLONE_LABELS:
        return game_text(catalog, "clone_activity", formal_id, raw)
    locale = game_source(catalog)
    shown = _entry_name(locale, formal_id, raw) or catalog_field(locale, scope, raw)
    if shown is None:
        shown = ui_enum_text(catalog, raw)
    if not isinstance(catalog, LiveCatalog):
        return str(shown)
    result = _CatalogField(shown)
    result.raw, result.scope, result.formal_id = raw, scope, formal_id
    return result
