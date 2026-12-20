# 复用插件卡片外观，按当前原生声明创建控件，轮询时保留用户还未提交的草稿。
import re

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QMessageBox, QSizePolicy, QVBoxLayout,
)

from src.app.theme import theme_color
from src.app.window_geometry import fit_dialog_to_available_screen
from src.domain.preferences.plugin_controls import PluginControl
from src.ui.common.enum_text import ui_enum_text
from src.ui.common.text_catalog import ElidedTextLabel, TextActionButton, plain_label, plain_tooltip
from src.ui.common.widgets import NoWheelComboBox, NoWheelSpinBox


class ToggleSwitch(QCheckBox):
    """Paint a compact switch while retaining checkbox keyboard semantics."""

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def minimumSizeHint(self) -> QSize:
        return QSize(104, 30)

    def sizeHint(self) -> QSize:
        return QSize(min(168, max(112, self.fontMetrics().horizontalAdvance(self.text()) + 60)), 30)

    def hitButton(self, point):
        # 原生复选框只响应默认方框和文字，点击自绘的右侧状态也应切换。
        return self.rect().contains(point)

    def setText(self, text):
        super().setText(text)
        self.setToolTip(plain_tooltip(text) if self.fontMetrics().horizontalAdvance(text) > 48 else "")

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setOpacity(1.0 if self.isEnabled() else 0.5)
        track = QRectF(0, 4, 46, 22)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme_color("#1f6feb" if self.isChecked() else "#30363d")))
        painter.drawRoundedRect(track, 11, 11)
        knob_x = 26 if self.isChecked() else 4
        painter.setBrush(QColor(theme_color("#f0f6fc")))
        painter.drawEllipse(QRectF(knob_x, 7, 16, 16))
        painter.setPen(QColor(theme_color("#c9d1d9")))
        painter.drawText(QRectF(56, 0, self.width() - 56, self.height()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width() - 56))
        # 自绘开关也必须显式呈现键盘焦点，不能只保留不可见的 checkbox 焦点状态。
        if self.hasFocus():
            painter.setPen(QPen(QColor(theme_color("#58a6ff")), 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(QRectF(.5, .5, self.width() - 1, self.height() - 1), 5, 5)


class _ReadbackSwitch(ToggleSwitch):
    """只发出切换意向，选中状态由同一插件实例的正式回读更新。"""

    requested = Signal(bool)

    def nextCheckState(self):
        self.requested.emit(not self.isChecked())


class _ChoiceBox(NoWheelComboBox):
    """保留共用禁滚轮与下拉交互，主题隐藏原生箭头时也显式展示可展开状态。"""

    def __init__(self):
        super().__init__()
        self.setStyleSheet("QComboBox::down-arrow {image: none; width: 0px; height: 0px;}")

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(self.palette().text().color(), 1.6))
        x = self.width() - 15 if self.layoutDirection() == Qt.LeftToRight else 15
        y = self.height() / 2
        painter.drawPolyline([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)])


def card_layout(frame, title, description, *, dynamic=False):
    frame.setObjectName("card")
    card = QVBoxLayout(frame)
    card.setContentsMargins(20, 14, 20, 14)
    card.setSpacing(9)
    row = QHBoxLayout()
    row.setSpacing(10)
    heading = ElidedTextLabel(title)
    font = heading.font()
    font.setBold(True)
    heading.setFont(font)
    row.addWidget(heading)
    status = ElidedTextLabel() if dynamic else plain_label()
    status.setObjectName("statusBadge")
    row.addWidget(status)
    row.addStretch()
    card.addLayout(row)
    # 长且无断词点的外部文本会撑开滚动区。保留完整提示和可访问名称。
    if re.search(r"[!-~]{20}", description):
        label = ElidedTextLabel(description)
    else:
        label = plain_label(description)
        label.setWordWrap(True)
    label.setStyleSheet(f"color:{theme_color('#8b949e')}")
    card.addWidget(label)
    return card, row, status


class ControlCard(QFrame):
    # 同一 key 在插件重载后可能代表另一项操作。提交时携带创建控件时的绑定。
    submitted = Signal(object, object)

    def __init__(self, control: PluginControl, text_catalog):
        super().__init__()
        self.control = control
        self.catalog = text_catalog
        self._editable = False
        self._draft = False
        title = ui_enum_text(text_catalog, control.title)
        self._title = title
        description = ui_enum_text(text_catalog, control.description)
        tr = text_catalog.render
        if control.kind == "integer":
            description = tr("plugins.controls.range", description=description,
                             minimum=control.minimum, maximum=control.maximum)
        card, row, self.status = card_layout(self, title, description, dynamic=True)
        self.apply_button = None
        if control.kind == "toggle":
            self.widget = _ReadbackSwitch()
            row.addWidget(self.widget)
            self.widget.requested.connect(self._submit)
        elif control.kind == "action":
            self.widget = TextActionButton(tr("plugins.controls.run"))
            row.addWidget(self.widget)
            self.widget.clicked.connect(lambda: self._submit(True))
        elif control.kind == "status":
            self.widget = ElidedTextLabel()
            self.widget.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            card.addWidget(self.widget)
        else:
            editor = QHBoxLayout()
            if control.kind == "integer":
                self.widget = NoWheelSpinBox()
                self.widget.setRange(control.minimum, control.maximum)
                self.widget.valueChanged.connect(self._edit)
                self.widget.lineEdit().textEdited.connect(self._edit)
            else:
                self.widget = _ChoiceBox()
                self.widget.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                self.widget.setMinimumContentsLength(9)
                for number, label in control.choices:
                    self.widget.addItem(ui_enum_text(text_catalog, label), number)
                self.widget.currentIndexChanged.connect(self._edit)
            self.widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.widget.setMaximumWidth(400)
            editor.addWidget(self.widget)
            self.apply_button = TextActionButton(tr("common.apply"))
            self.apply_button.setObjectName(f"plugin_{control.key}_apply")
            self.apply_button.setAccessibleName(tr("plugins.controls.apply", name=title))
            self.apply_button.clicked.connect(lambda: self._submit(self._editor_value()))
            editor.addWidget(self.apply_button)
            editor.addStretch()
            card.addLayout(editor)
        self.widget.setObjectName(f"plugin_{control.key}")
        self.widget.setAccessibleName(title)
        self.widget.setAccessibleDescription(description)

    @property
    def focus_order(self):
        return (self.widget, self.apply_button) if self.apply_button is not None else (self.widget,)

    def _submit(self, value):
        if self._editable and self.control.accepts(value):
            self.submitted.emit(self, value)

    def _editor_value(self):
        if self.control.kind == "integer":
            return self.widget.value() if self.widget.hasAcceptableInput() else None
        return self.widget.currentData()

    def _edit(self):
        self._draft = True
        self._update_apply()

    def _update_apply(self):
        value = self._editor_value()
        if self.control.kind == "choice":
            self.widget.setToolTip(plain_tooltip(self.widget.currentText()))
        self.apply_button.setEnabled(self._editable and value is not None and value != self.control.value)

    def sync(self, control: PluginControl, *, value, editable, raw_status):
        self.control = control
        self._editable = editable
        if control.kind == "status":
            # 状态值与无障碍名称使用同一译文，不改动原生回读值。
            displayed = ui_enum_text(self.catalog, control.value)
            self.widget.setText(displayed)
            self.widget.setAccessibleName(self.catalog.render(
                "plugins.controls.value", name=self._title, value=displayed,
            ))
            return
        if control.kind == "toggle" and raw_status == "等待应用" and self.widget.hasFocus():
            # 等待回读期间开关会被禁用。焦点暂留当前卡，用户已移到其他控件则不抢回。
            self.status.setFocus(Qt.OtherFocusReason)
        self.widget.setEnabled(editable)
        if control.kind == "toggle":
            with QSignalBlocker(self.widget):
                self.widget.setChecked(value)
            caption = "ui.plugins.refresh_wheel.wheel_toggle" if value else "teams.graduation.state.closed"
            self.widget.setText(self.catalog.render(caption))
            if editable and self.status.hasFocus():
                self.widget.setFocus(Qt.OtherFocusReason)
        elif self.apply_button is not None:
            # 原生读回与输入独立。只有读回与草稿吻合时才允许后续轮询继续跟随。
            if not self._draft:
                with QSignalBlocker(self.widget):
                    if control.kind == "integer":
                        if self.widget.value() != value:
                            self.widget.setValue(value)
                    else:
                        if self.widget.currentData() != value:
                            self.widget.setCurrentIndex(self.widget.findData(value))
            elif self._editor_value() == control.value and not self.widget.hasFocus():
                self._draft = False
            self._update_apply()


def confirm_action(parent, control: PluginControl, text_catalog) -> bool:
    # 确认窗口归页面。等待用户决定期间即使卡片消失，也可在回到页面后核对绑定。
    message = QMessageBox(parent)
    message.setIcon(QMessageBox.Warning)
    message.setTextFormat(Qt.PlainText)
    message.setWindowTitle(text_catalog.render("plugins.controls.confirm_title"))
    message.setText(text_catalog.render(
        "plugins.controls.confirm", name=ui_enum_text(text_catalog, control.title),
        description=ui_enum_text(text_catalog, control.description),
    ))
    message.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
    message.setDefaultButton(QMessageBox.Cancel)
    message.setEscapeButton(QMessageBox.Cancel)
    message.adjustSize()
    fit_dialog_to_available_screen(message)
    QApplication.beep()
    try:
        return message.exec() == QMessageBox.Ok
    finally:
        message.deleteLater()
