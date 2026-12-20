# 只在控件展示边界按稳定身份取游戏译文，保留切换语言所需的原始参数。
from src.integrations.preferences.game_text import game_source, CLONE_LABELS, game_value
from src.ui.common.live_language import LiveCatalog, Rendered


class GameText(Rendered):
    def translated(self, catalog):
        return self.transform(game_value(game_source(catalog), *self.binding))


def game_text(catalog, table, identity, source, field="name_zh", *, transform=str):
    if not source:
        return ""
    pk = identity if isinstance(identity, tuple) else (identity,)
    if transform is str and table == "clone_activity" and field == "name_zh" and len(pk) == 1:
        label = CLONE_LABELS.get((pk[0], source))
        if label:
            from src.ui.common.text_catalog import resolve_text_catalog

            key, number = label
            params = {"number": number} if number is not None else {}
            return resolve_text_catalog(catalog).render(key, **params)
    binding = (table, pk, field, source)
    value = GameText(transform(game_value(game_source(catalog), *binding)))
    if not isinstance(catalog, LiveCatalog):
        return str(value)
    value.binding = binding
    value.transform = transform
    return value
