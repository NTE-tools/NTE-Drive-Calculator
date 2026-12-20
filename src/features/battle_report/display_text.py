# 战报仅投影展示名；原始事实、检索源和编辑器身份不使用译文。
from src.integrations.preferences.game_text import game_source, catalog_field
from src.ui.common.game_display import role_title
from src.ui.common.game_text import game_text
from src.ui.common.live_language import LiveCatalog, Rendered


class _Caption(Rendered):
    def translated(self, catalog):
        return _lookup(catalog, *self.source)


def _lookup(catalog, raw, scope):
    locale = game_source(catalog)
    value = catalog_field(locale, scope, raw)
    if scope == "monster" and value is None:
        value = catalog_field(locale, "scene", raw)
    return value or raw


def scene(catalog, raw, scope="scene"):
    if not raw or isinstance(raw, Rendered):
        return raw
    text = _lookup(catalog, raw, scope)
    if not isinstance(catalog, LiveCatalog):
        return str(text)
    caption = _Caption(text)
    caption.source = (raw, scope)
    return caption


def skill(catalog, name, ability_id=None):
    if ability_id:
        return game_text(catalog, "gameplay_ability_catalog", ability_id, name)
    return scene(catalog, name, "mechanics")


def actor(catalog, row):
    return role_title(catalog, row.character_name, getattr(row, "character_id", None))


def target_caption(catalog, target):
    # 轨外之境的 target_id 是刷怪位置，不是怪物模板 ID。
    name = target["name_zh"]
    key = target.get("monster_manual_id") or target.get("target_id")
    if key and not target.get("monster_class_path"):
        return game_text(catalog, "monster_catalog", key, name)
    return scene(catalog, name, "monster")
