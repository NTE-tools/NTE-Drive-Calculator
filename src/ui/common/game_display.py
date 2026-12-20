# 游戏动态展示：复合标题、只读表格和搜索选项只刷新显示，不回调业务。
from collections import Counter

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QTableWidgetItem

from src.ui.common.game_text import game_text
from src.ui.common.gear_text import gear_text
from src.ui.common.live_language import Rendered


class _Joined(Rendered):
    def translated(self, catalog):
        return self.separator.join(
            part.translated(catalog) if isinstance(part, Rendered) else part for part in self.parts
        )


def joined(separator, parts):
    parts = tuple(parts)
    value = separator.join(parts)
    if not any(isinstance(p, Rendered) for p in parts):
        return value
    result = _Joined(value)
    result.parts, result.separator = parts, separator
    return result


def role_title(catalog, name, character_id=None, *, custom=False):
    if custom:
        return name
    if character_id is not None:
        return game_text(catalog, "character", character_id, name)
    return gear_text(catalog, name, "character")


def display_cell(table, row, column, caption):
    item = table.item(row, column)
    if item is None:
        item = QTableWidgetItem(caption)
        table.setItem(row, column, item)
    elif item.text() != caption:
        item.setText(caption)
    # 绑定在单元格本身，排序、替换或减少行数后不会把旧文本写到新行。
    item._game_source = caption if isinstance(caption, Rendered) else None
    item._game_shown = item.text()
    table._game_columns = getattr(table, "_game_columns", set()) | {column}


def _labels(catalog, values, table):
    labels = [gear_text(catalog, v, table) for v in values]
    counts = Counter(labels)
    original = set(values)
    return [f"{label} · {v}" if counts[label] > 1 or (label != v and label in original)
            else label for v, label in zip(values, labels)]


def add_choices(combo, catalog, values, table):
    values = tuple(values)
    for label, value in zip(_labels(catalog, values, table), values):
        combo.addItem(label, value)
    combo._game_choices = (values, table)


def refresh_choices(combo, catalog):
    values, table = combo._game_choices
    if tuple(combo.itemData(i) for i in range(combo.count())) != values:
        return
    edit = combo.lineEdit()
    index = combo.currentIndex()
    draft = edit.text()
    typed = index < 0 or draft != combo.itemText(index) or edit.isModified()
    cursor, start, length = edit.cursorPosition(), edit.selectionStart(), len(edit.selectedText())
    with QSignalBlocker(combo), QSignalBlocker(edit):
        for i, caption in enumerate(_labels(catalog, values, table)):
            if combo.itemText(i) != caption:
                combo.setItemText(i, caption)
        if typed and edit.text() != draft:
            edit.setText(draft)
            edit.setModified(True)
            edit.setCursorPosition(cursor)
            if start >= 0:
                edit.setSelection(start, length)
        combo.refresh_search_items()


def refresh_cells(table, catalog):
    with QSignalBlocker(table):
        for row in range(table.rowCount()):
            for column in table._game_columns:
                item = table.item(row, column)
                hint = getattr(item, "_game_tooltip", None)
                if hint is not None:
                    item.setToolTip(hint.translated(catalog))
                source = getattr(item, "_game_source", None)
                if source is not None and item.text() == item._game_shown:
                    text = source.translated(catalog)
                    if text != item.text():
                        item.setText(text)
                        item._game_shown = text


class _Hint(Rendered):
    def translated(self, catalog):
        from src.ui.common.text_catalog import plain_tooltip
        return plain_tooltip(self.caption.translated(catalog))


def game_hint(caption):
    from src.ui.common.text_catalog import plain_tooltip
    result = plain_tooltip(caption)
    if not isinstance(caption, Rendered):
        return result
    hint = _Hint(result)
    hint.caption = caption
    return hint


def list_caption(item, caption):
    item.setToolTip(caption)
    if isinstance(caption, Rendered):
        item.listWidget()._game_list = True
        item._game_source = caption
        item._game_shown = item.text()


def refresh_list(widget, catalog):
    # 列表只刷新绑定的项，保持选中状态、隐藏状态和 UserRole 身份。
    with QSignalBlocker(widget):
        for index in range(widget.count()):
            item = widget.item(index)
            source = getattr(item, "_game_source", None)
            if source is not None and item.text() == item._game_shown:
                text = source.translated(catalog)
                if item.text() != text:
                    item.setText(text)
                    item._game_shown = text
                detail = getattr(item, "_game_detail", "")
                if isinstance(detail, Rendered):
                    detail = detail.translated(catalog)
                item.setToolTip(text + ("\n" + detail if detail else ""))

class _FieldCaption(Rendered):
    def translated(self, catalog):
        from src.integrations.preferences.game_text import game_source, catalog_field, gear_caption
        from src.ui.common.enum_text import ui_enum_text

        if self.scope:
            value = catalog_field(game_source(catalog), self.scope, self.raw)
            if value:
                return value
        for table in self.tables:
            value = gear_caption(game_source(catalog), table, self.raw)
            if value != self.raw:
                return value
        return ui_enum_text(catalog, self.raw)


def field_caption(catalog, raw, *tables, scope=None):
    """只用于已确认的静态字段，不对用户命名、ID 或搜索值执行翻译。"""
    from src.ui.common.live_language import LiveCatalog
    from src.ui.common.text_catalog import resolve_text_catalog

    if not raw or isinstance(raw, Rendered):
        return raw
    catalog = resolve_text_catalog(catalog)
    source = _FieldCaption(raw)
    source.raw, source.tables, source.scope = raw, tables, scope
    value = _FieldCaption(source.translated(catalog))
    value.raw, value.tables, value.scope = raw, tables, scope
    return value if isinstance(catalog, LiveCatalog) else str(value)
