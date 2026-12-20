# 按原始文案或稳定键刷新已有控件，不重建页面、任务或账号上下文。
from __future__ import annotations

from PySide6.QtCore import QObject, QSignalBlocker
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QGroupBox, QLabel, QMenu, QTabWidget, QTableWidget, QWidget,
)

from src.integrations.static_catalog.game_names import official_game_names


class Rendered(str):
    """只携带展示所需的键与参数；不从译文反查业务值。"""

    def translated(self, catalog):
        values = {k: v.translated(catalog) if isinstance(v, Rendered) else v for k, v in self.values.items()}
        text = catalog.render(self.key, **{k: str(v) if isinstance(v, Rendered) else v for k, v in values.items()})
        if getattr(self, "tooltip", False):
            from src.ui.common.text_catalog import plain_tooltip
            return plain_tooltip(text)
        return text


class LiveCatalog:
    """页面共享一个只读入口，切换时替换其不可变目录快照。"""

    def __init__(self, catalog):
        self.current = catalog

    def __getattr__(self, name):
        return getattr(self.current, name)

    def render(self, key, **values):
        plain = {k: str(v) if isinstance(v, Rendered) else v for k, v in values.items()}
        text = Rendered(self.current.render(key, **plain))
        text.key, text.values = key, values
        return text


def remember(obj, method, args):
    # 只跟踪展示属性。输入框内容、可编辑表格、模型和用户数据不存入翻译绑定。
    if not args or not isinstance(obj, (QWidget, QAction)) or getattr(obj, "_ui_verbatim", False):
        return
    key = method
    value = args[0]
    if method == "__init__":
        if isinstance(obj, (QLabel, QAbstractButton, QAction)):
            key = "setText"
        elif isinstance(obj, (QGroupBox, QMenu)):
            key = "setTitle"
        else:
            return
        value = next((a for a in args if isinstance(a, str)), None)
    elif method == "setText" and not isinstance(obj, (QLabel, QAbstractButton, QAction)):
        return
    elif isinstance(obj, QComboBox):
        if method not in ("addItem", "insertItem", "setItemText", "addItems", "setToolTip", "setWindowTitle"):
            return
        if method in ("addItem", "insertItem", "setItemText", "addItems"):
            index = args[0] if method in ("insertItem", "setItemText") else obj.count() - 1
            if method == "addItems":
                for i, source in enumerate(args[0], obj.count() - len(args[0])):
                    remember(obj, "setItemText", (i, source))
                return
            if index < 0 or index >= obj.count():
                return
            value = next((a for a in args if isinstance(a, str)), None)
            key = ("item", index)
    elif isinstance(obj, QTabWidget) and method in ("addTab", "insertTab", "setTabText"):
        index = obj.count() - 1 if method == "addTab" else args[0]
        key, value = ("tab", index), args[-1]
    elif isinstance(obj, QTableWidget) and method in ("setHorizontalHeaderLabels", "setVerticalHeaderLabels"):
        header = obj.horizontalHeaderItem if method == "setHorizontalHeaderLabels" else obj.verticalHeaderItem
        for i, source in enumerate(value):
            if header(i) is not None:
                obj.__dict__.setdefault("_ui_sources", {})[(method, i)] = (source, header(i).text())
        return
    elif method not in ("setText", "setAccessibleName", "setAccessibleDescription", "setToolTip", "setWindowTitle", "setPlaceholderText", "setTitle", "setPrefix", "setSuffix"):
        return
    if not isinstance(value, str):
        return
    if isinstance(key, tuple):
        shown = obj.itemText(key[1]) if key[0] == "item" else obj.tabText(key[1])
    else:
        getter = key[3].lower() + key[4:]
        shown = getattr(obj, getter)()
    obj.__dict__.setdefault("_ui_sources", {})[key] = (value, shown)


def _refresh(obj, catalog, project):
    bindings = getattr(obj, "_ui_sources", {})
    caption = getattr(obj, "_caption_source", None)
    if isinstance(caption, str):
        text = caption.translated(catalog) if isinstance(caption, Rendered) else project(caption)
        if hasattr(obj, "_catalog_text_filter"):
            from src.ui.common.text_catalog import set_button_text
            set_button_text(obj, text)
        else:
            obj.setText(text)
        obj._caption_source = caption
    for key, (source, previous) in list(bindings.items()):
        if key == "setText" and caption is not None:
            continue
        if isinstance(key, tuple):
            kind, index = key
            if kind == "item":
                if obj.isEditable() or index >= obj.count() or obj.itemText(index) != previous:
                    continue
                setter = lambda x: obj.setItemText(index, x)
            elif kind == "tab":
                if index >= obj.count() or obj.tabText(index) != previous:
                    continue
                setter = lambda x: obj.setTabText(index, x)
            else:
                item = (obj.horizontalHeaderItem if kind == "setHorizontalHeaderLabels"
                        else obj.verticalHeaderItem)(index)
                if item is None or item.text() != previous:
                    continue
                setter = item.setText
        else:
            if getattr(obj, key[3].lower() + key[4:])() != previous:
                continue
            setter = getattr(obj, key)
        text = source.translated(catalog) if isinstance(source, Rendered) else project(source)
        if text != previous:
            if key in ("setPrefix", "setSuffix"):
                # 不覆盖尚未确认的数字输入；仅在只读展示状态下更新单位。
                edit = obj.lineEdit()
                if edit.hasFocus() and edit.isModified():
                    continue
                with QSignalBlocker(obj), QSignalBlocker(edit):
                    setter(text)
            else:
                with QSignalBlocker(obj):
                    setter(text)
            bindings[key] = (source, str(text))


def refresh_language(window, catalog):
    from src.ui.common.game_display import refresh_cells, refresh_choices, refresh_list
    from src.ui.common.display_projection import project, set_display_catalog
    if not hasattr(window, "_language_excluded"):
        window._language_excluded = official_game_names(window.app_context.paths.static_database_path)
    window.text_catalog.current = catalog
    set_display_catalog(catalog, excluded=window._language_excluded)
    enabled = window.updatesEnabled()
    window.setUpdatesEnabled(False)
    try:
        for obj in [window, *window.findChildren(QObject)]:
            if hasattr(obj, "_refresh_display_language"):
                obj._refresh_display_language(catalog)
            if hasattr(obj, "_game_choices"):
                refresh_choices(obj, catalog)
            if hasattr(obj, "_game_list"):
                refresh_list(obj, catalog)
            if hasattr(obj, "_game_columns"):
                refresh_cells(obj, catalog)
            if hasattr(obj, "_ui_sources") or hasattr(obj, "_caption_source"):
                _refresh(obj, catalog, project)
        for key, button in window._nav_buttons.items():
            caption = window.text_catalog.render("navigation.page." + key)
            button.setText(("　  " if key == "home" else "") + caption)
    finally:
        window.setUpdatesEnabled(enabled)
