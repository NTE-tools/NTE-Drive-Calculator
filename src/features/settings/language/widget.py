# 以明确 ID 编辑本机语言偏好，慢文件操作复用提交通道且不触发自动重启。
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from src.features.settings.language.controller import LanguageActionResult, LanguageController
from src.services.preferences.language_settings_service import LanguageSettingsService
from src.ui.common.widgets import NoWheelComboBox


class LanguageSettingsWidget(QWidget):
    changed = Signal(object)

    def __init__(self, service: LanguageSettingsService, parent=None):
        super().__init__(parent)
        self._controller = LanguageController(service, self)
        selection = self._controller.selection
        self._catalog = selection.catalog
        self.setObjectName("languageSettings")
        self.setMinimumWidth(164)
        self._closing = False
        self._controller.started.connect(self._started)
        self._controller.completed.connect(self._completed)
        self._controller.settled.connect(self._settled)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 12)
        layout.setSpacing(5)
        self.combo = NoWheelComboBox()
        self.combo._ui_verbatim = True
        self.combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.combo.setAccessibleName(self._catalog.render("settings.language.label"))
        self.combo.setToolTip(self._catalog.render("settings.language.scope"))
        for catalog in self._controller.choices():
            self.combo.addItem(catalog.display_name, catalog.locale)
        self.combo.setCurrentIndex(self.combo.findData(self._catalog.locale))
        self.combo.activated.connect(self._confirm)
        row = QHBoxLayout()
        row.setSpacing(4)
        layout.addLayout(row)
        row.addWidget(self.combo, 1)
        self.install_button = QPushButton()
        self.install_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.install_button.clicked.connect(self._choose_file)
        self.install_button.setStyleSheet("margin: 0; padding: 2px 4px; text-align: center;")
        self._import_caption()
        self.install_button.setFixedHeight(self.combo.sizeHint().height())
        self.combo.installEventFilter(self)
        row.addWidget(self.install_button)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        if selection.warning_code:
            self.status.setText(self._catalog.render("settings.language.fallback", reason=self._reason(selection.warning_code, preference=True)))
        self.status.setVisible(bool(self.status.text()))
        layout.addWidget(self.status)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self.combo:
            self.install_button.setFixedHeight(event.size().height())
        return super().eventFilter(watched, event)

    def _reason(self, code, *, preference=False):
        # 展示简短译文，错误码仍留在 Controller 的结构化结果中。
        if preference and code == "invalid_locale":
            code = "invalid_preferences"
        kind = {"invalid_preferences": "preferences",
                "file_operation_failed": "file", "operation_failed": "operation"}.get(code, "patch")
        return self._catalog.render(f"settings.language.error.{kind}")

    def _buttons(self):
        return (self.install_button,)

    def is_running(self):
        return self._controller.is_running()

    def _started(self):
        self.status.show()
        self.combo.setEnabled(False)
        for button in self._buttons():
            button.setEnabled(False)
        self.status.setText(self._catalog.render("common.operation.processing"))

    def _completed(self, result: LanguageActionResult, installed):
        self.combo.setCurrentIndex(self.combo.findData(self._catalog.locale))
        self.status.show()
        if result.error_code:
            self.status.setText(self._catalog.render("common.operation.failed", reason=self._reason(result.error_code)))
            return
        catalog = result.catalog
        if catalog is None:
            self._unexpected_failure("")
            return
        index = self.combo.findData(catalog.locale)
        if index < 0:
            self.combo.addItem(catalog.display_name, catalog.locale)
            index = self.combo.count() - 1
        else:
            self.combo.setItemText(index, catalog.display_name)
        if installed and catalog.locale != self._catalog.locale:
            self.status.setText(self._catalog.render("settings.language.installed", language=catalog.display_name))
            return
        self.combo.setCurrentIndex(index)
        self.status.hide()
        self._catalog = catalog
        self.changed.emit(catalog)
        self.combo.setAccessibleName(catalog.render("settings.language.label"))
        self.combo.setToolTip(catalog.render("settings.language.scope"))
        self._import_caption()

    def _import_caption(self):
        full = self._catalog.render("settings.language.install")
        self.install_button.setAccessibleName(full)
        self.install_button.setToolTip(full)
        self.install_button.setText(self._catalog.render("settings.language.import_short"))
        button = self.install_button
        original = min(76, button.sizeHint().width() + 4)
        # 侧栏宽度固定，给语言名和下拉箭头预留空间。
        label = self.combo.fontMetrics().horizontalAdvance(self.combo.currentText())
        sidebar = self.parentWidget()
        width = sidebar.width() if sidebar and sidebar.objectName() == "sidebar" else 200
        available = width - self.layout().contentsMargins().left() - self.layout().contentsMargins().right() - 4
        minimum = button.fontMetrics().horizontalAdvance(button.text()) + 12
        button.setFixedWidth(max(minimum, min(round(original * 1.5), available - label - 32)))

    def _unexpected_failure(self, _error):
        self.status.setText(self._catalog.render("common.operation.failed", reason=self._reason("operation_failed")))

    def _settled(self, _success):
        if self._closing:
            self.close()
            return
        self.combo.setEnabled(True)
        for button in self._buttons():
            button.setEnabled(True)

    def _confirm(self):
        self._controller.select(self.combo.currentData())

    def _choose_file(self):
        filters = self._catalog.render("settings.language.file_filter")
        # 可翻译的是文件类型名称，扩展名不能由外部补丁放宽。
        label = filters.split("(", 1)[0].split(";;", 1)[0].strip()
        filters = f"{label} (*.json)"
        path, _filter = QFileDialog.getOpenFileName(self, self._catalog.render("settings.language.file_title"),
                                                  "", filters)
        if path:
            self._controller.install(path)

    def closeEvent(self, event):
        self._closing = True
        self._controller.close()
        if self.is_running():
            event.ignore()
            return
        super().closeEvent(event)
