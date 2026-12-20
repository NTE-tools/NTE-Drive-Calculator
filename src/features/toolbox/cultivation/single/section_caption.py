# 养成分组仅按已冻结目标精确绑定模板，不拆分标签或改写计算结果。
from src.ui.common.enum_text import ui_enum_text
from src.ui.common.game_text import game_text
from src.ui.common.text_catalog import resolve_text_catalog


def section_caption(label, catalog, seed, fork):
    base = resolve_text_catalog(None)
    catalog = resolve_text_catalog(catalog)
    for kind in ("character_level", "character_breakthrough"):
        key = "progression.planner.section." + kind
        if label == base.render(key):
            return catalog.render(key)
    if fork:
        for kind in ("fork_upgrade", "fork_breakthrough"):
            key = "progression.planner.section." + kind
            if label == base.render(key, fork_name=fork.fork_name):
                return catalog.render(key, fork_name=game_text(catalog, "fork_item", fork.fork_id, fork.fork_name))
    key = "progression.planner.section.skill"
    matches = [item for item in getattr(seed, "skills", ())
               if label == base.render(key, category=item.category, name=item.name)]
    if len(matches) != 1:
        return label
    item = matches[0]
    return catalog.render(key, category=ui_enum_text(catalog, item.category),
                          name=game_text(catalog, "gameplay_ability_catalog", item.skill_id, item.name))
