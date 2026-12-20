# 按正式身份和原文校验独立游戏词库，不覆盖 UI 补丁或静态数据。
from functools import lru_cache
import json
import re

from src.integrations.runtime.bundled_resources import bundled_root
from src.domain.localization.catalog import GameSource
from src.integrations.preferences.locale_files import LANGUAGE_SOURCES, read_catalog_file
from src.integrations.preferences.language_bundle import split


# 仅对已核对的原始身份和原文提供展示标签；正式名称上线后自动退出兜底。
CLONE_LABELS = {
    ("DLC_dynamic_Boss017", "玛门副本"): ("catalog.clone.mammon", None),
    ("Trailclone_exp_test", "角色天赋本测试"): ("catalog.clone.test", None),  # ui-text: internal
    ("DLC_UGC_Racing", "DLC_UGC_Racing"): ("catalog.clone.unnamed", 1),
    ("GuardianGoddess_Battle", "GuardianGoddess_Battle"): ("catalog.clone.unnamed", 2),
    ("Map_Tetris_Connected", "Map_Tetris_Connected"): ("catalog.clone.unnamed", 3),
    ("Museum_Lamp_03", "<!>钨丝3"): ("catalog.clone.unnamed", 4),  # ui-text: internal
    ("TeachClone", "TeachClone"): ("catalog.clone.unnamed", 5),
}

@lru_cache(maxsize=3)
def _messages(locale):
    if isinstance(locale, GameSource):
        return {**_messages(locale.locale), **locale.messages}
    if locale not in LANGUAGE_SOURCES:
        return {}
    path = bundled_root() / "assets" / "locales" / (locale + ".json")
    try:
        ui, layers = split(read_catalog_file(path))
    except (OSError, ValueError, RecursionError):
        return {}
    if not layers or ui["locale"] != locale:
        return {}
    return {key: pair for layer in layers for key, pair in layer["messages"].items()}


def game_value(locale, table, pk, field, original):
    identity = json.dumps([table, *map(str, pk), field], separators=(",", ":"), ensure_ascii=False)
    pair = _messages(locale).get(identity)
    if (isinstance(pair, (tuple, list)) and len(pair) == 2 and pair[0] == original
            and isinstance(pair[1], str) and pair[1].strip()):
        return pair[1]
    return original


# 旧冻结结果有时只有中文展示名。只允许同一字段域中译文唯一的精确匹配。
@lru_cache(maxsize=4)
def _gear_index(locale):
    names = {}
    for key, pair in _messages(locale).items():
        if not isinstance(pair, (tuple, list)) or len(pair) != 2 or not all(isinstance(s, str) and s.strip() for s in pair):
            continue
        try:
            parts = json.loads(key)
        except ValueError:
            continue
        if not isinstance(parts, list) or len(parts) != 3 or not all(isinstance(p, str) for p in parts):
            continue
        table, _, field = parts
        if table == "equipment_attribute":
            if field not in ("display_name_zh", "filter_name_zh"):
                continue
        elif table not in ("character", "equipment_suit", "fork_item", "equipment_item", "gameplay_ability_catalog") or field != "name_zh":
            continue
        source, target = pair
        names.setdefault((table, source), set()).add(target)
        if table == "equipment_suit" and source.startswith("「") and source.endswith("」"):
            names.setdefault((table, source[1:-1]), set()).add(target.strip("「」"))
    return {key: next(iter(values)) for key, values in names.items() if len(values) == 1}


def gear_caption(locale, table, source):
    if locale == "zh-CN":
        return source
    index = _gear_index(locale)
    # 同一伤害属性在评分结果与图鉴中的展示名不同；不回写业务键。
    if table == "equipment_attribute" and source in ("伤害增加%", "伤害增加"):
        label = index.get((table, "通用伤害增强"))
        if label:
            return label.removesuffix("%") + ("%" if source.endswith("%") else "")
    if table == "equipment_attribute" and source.endswith("%"):
        return index.get((table, source[:-1]), source[:-1]).removesuffix("%") + "%"
    return index.get((table, source), source)


# 资料库部分展示模型只提供整段原文。按用途限定候选域，冲突时不猜测。
_SCOPES = {
    "scene": frozenset({
        "monster_catalog", "abyss_level", "abyss_monster_pool_entry", "catalog_outer_realm_season",
        "clone_activity", "clone_activity_category", "divination_buff", "feast_mechanism_detail",
        "feast_stage_mechanism_option", "feast_option", "feast_stage", "feast_stage_difficulty", "feast_stage_option",
        "high_risk_commission", "outer_realm_season_buff", "progression_item", "localized_term_name",
    }),
    "monster": frozenset({"monster_catalog"}),
    "mechanics": frozenset({"combat_effect_definition", "localized_term_name", "equipment_attribute",
                            "gameplay_ability_catalog", "character", "fork_item", "equipment_suit"}),
    "term": frozenset({"localized_term_name", "item_quality_term", "fork_type"}),
}


def _plain_scene(text):
    value = re.sub(r"<(?![^<>]*[가-힣])[^>]+>", "", text)
    return "\n".join(line.strip() for line in value.splitlines() if line.strip())


@lru_cache(maxsize=3)
def _catalog_fields(locale):
    index = {}
    for key, pair in _messages(locale).items():
        if not isinstance(pair, (tuple, list)) or len(pair) != 2 or not all(isinstance(v, str) and v.strip() for v in pair):
            continue
        try:
            parts = json.loads(key)
        except ValueError:
            continue
        if not isinstance(parts, list) or len(parts) < 3 or not all(isinstance(v, str) for v in parts):
            continue
        for scope, tables in _SCOPES.items():
            if parts[0] in tables:
                index.setdefault((scope, pair[0]), set()).add(pair[1])
                # 玩法展示模型在交给 Qt 前已去掉颜色标记，并压缩空行。
                if scope == "scene" and parts[-1] == "description_zh":
                    clean = _plain_scene(pair[0])
                    if clean and clean != pair[0]:
                        index.setdefault((scope, clean), set()).add(_plain_scene(pair[1]))
    return {k: next(iter(v)) for k, v in index.items() if len(v) == 1}


def catalog_field(locale, scope, source):
    if locale == "zh-CN" or scope not in _SCOPES:
        return None
    return _catalog_fields(locale).get((scope, source))


def game_source(catalog):
    return getattr(catalog, "game_source", None) or getattr(catalog, "locale", "zh-CN")
