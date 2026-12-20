# 只绑定技能说明的原始主键，不将展示译文写回技能对象。
import re

from src.ui.common.game_display import game_hint, joined
from src.ui.common.game_text import game_text


_MARKUP = re.compile(r"<(?![^<>]*[가-힣])[^>]+>")


def plain(value: str | None) -> str:
    text = _MARKUP.sub("", value or "")
    return " ".join(text.replace("</>", "").split())


def skill_hint(catalog, action):
    source = action.passive or action.skill
    parts = []
    for row in getattr(source, "descriptions", ()):
        for field in ("title_zh", "unlock_description_zh"):
            raw = getattr(row, field, None)
            if raw:
                parts.append(game_text(
                    catalog, "gameplay_ability_description", (action.ability_id, row.ordinal),
                    raw, field, transform=plain,
                ))
    return game_hint(joined("\n", parts))
