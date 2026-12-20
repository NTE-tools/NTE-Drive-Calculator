# 装备显示绑定只持有原文和格式，不回写快照、筛选键或计算权重。
from src.integrations.preferences.game_text import game_source, gear_caption
from src.ui.common.enum_text import ui_enum_text
from src.ui.common.game_text import GameText, game_text
from src.ui.common.live_language import LiveCatalog, Rendered


class GearText(GameText):
    def translated(self, catalog):
        return gear_caption(game_source(catalog), self.table, self.source) + self.suffix


def gear_text(catalog, source, table="equipment_attribute", *, suffix=""):
    source = str(source or "")
    text = gear_caption(game_source(catalog), table, source) + suffix
    if not isinstance(catalog, LiveCatalog):
        return text
    result = GearText(text)
    result.table, result.source, result.suffix = table, source, suffix
    return result


def display_stat(catalog, stat):
    return {**stat, "label": gear_text(catalog, stat.get("label"))}


class _RoleScore(Rendered):
    def translated(self, catalog):
        return "\n".join(x.translated(catalog) if isinstance(x, Rendered) else x for x in self.lines)


def loadout_caption(catalog, state, fallback, score=None):
    name = str(state.get("_display_name") or fallback)
    # 只有角色原名可投影；自定义槽位即便碰巧与正式角色同名也不翻译。
    if (not state.get("_is_custom_role") and state.get("_character_id") is not None
            and name == state.get("_role_name", fallback)
            and (state.get("_role_slot_states") or state.get("_loadout_slot_name", "主力") == "主力")):
        name = game_text(catalog, "character", state["_character_id"], name)
    if score is None:
        return name
    result = _RoleScore(f"{name}\n{score}")
    result.lines = (name, score)
    return result if isinstance(catalog, LiveCatalog) else str(result)


def item_caption(catalog, item):
    source = item.get("display_name") or item.get("item_name")
    if item.get("kind") in ("core", "tape"):
        return gear_text(catalog, source, "equipment_suit")
    if source and source == item.get("title"):
        return ui_enum_text(catalog, source)
    return gear_text(catalog, source, "equipment_item")


def matches_caption(catalog, item, needle, owner=None):
    if not needle or game_source(catalog) == "zh-CN":
        return False
    locale = game_source(catalog)
    values = [item_caption(catalog, item), gear_caption(locale, "equipment_item", item.get("item_name") or ""),
              gear_caption(locale, "character", owner or item.get("equipped_character_name") or "")]
    for group in ("main_stats", "sub_stats"):
        values.extend(gear_caption(locale, "equipment_attribute", str(stat.get("label") or ""))
                      for stat in item.get(group) or ())
    return needle in " ".join(values).casefold()
