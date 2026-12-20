# 展示简洁清晰的清理结果弹窗，风格与组件升级引导保持一致并适配三主题。
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QProgressBar, QSizePolicy, QVBoxLayout

from src.app.theme import themed_style
from src.app.window_geometry import fit_dialog_to_available_screen
from src.ui.common.enum_text import ui_enum_text
from src.ui.common.text_catalog import TextActionButton, plain_label, resolve_text_catalog


_TONE_ACCENT = {
    "active": "#58a6ff",
    "success": "#3fb950",
    "warning": "#d2991d",
    "error": "#f85149",
}


def _repolish(widget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class CleanupResultDialog(QDialog):
    """清理结果独立展示，不把环境连接状态当清理成功。"""

    def __init__(self, parent, *, continue_upgrade: bool = False, text_catalog=None):
        super().__init__(parent)
        self.text_catalog = resolve_text_catalog(text_catalog)
        self._continue_upgrade = continue_upgrade
        self.setObjectName("gameDirectoryCleanupDialog")
        self.setWindowTitle(
            self.text_catalog.render("settings.page.build_environment_card.equipment_plugin_stop_button")
        )
        self.setWindowModality(Qt.WindowModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self.badge = plain_label(self)
        self.badge.setObjectName("statusBadge")
        title_row.addWidget(self.badge, 0, Qt.AlignVCenter)
        self.title = plain_label(self)
        self.title.setObjectName("cleanupResultTitle")
        self.title.setStyleSheet(themed_style("color:#f0f6fc;font-size:17px;font-weight:700;"))
        title_row.addWidget(self.title, 1, Qt.AlignVCenter)
        header.addLayout(title_row)

        self.detail_label = plain_label(self)
        self.detail_label.setObjectName("cleanupResultDetail")
        self.detail_label.setTextFormat(Qt.PlainText)
        self.detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet(themed_style("color:#8b949e;font-size:13px;"))
        header.addWidget(self.detail_label)
        layout.addLayout(header)

        self.progress = QProgressBar(self)
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setStyleSheet(themed_style(
            "QProgressBar{background:#21262d;border:none;border-radius:3px;}"
            "QProgressBar::chunk{background:#58a6ff;border-radius:3px;}"
        ))
        layout.addWidget(self.progress)

        self.guide_card = QFrame(self)
        self.guide_card.setObjectName("cleanupResultGuideCard")
        self.guide_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.guide_card.setStyleSheet(themed_style(
            "QFrame#cleanupResultGuideCard{background:#161b22;border:1px solid #21262d;border-radius:8px;}"
        ))
        guide_row = QHBoxLayout(self.guide_card)
        guide_row.setContentsMargins(12, 12, 14, 12)
        guide_row.setSpacing(12)
        self._guide_accent = QFrame(self.guide_card)
        self._guide_accent.setFixedWidth(3)
        guide_row.addWidget(self._guide_accent)
        guide_layout = QVBoxLayout()
        guide_layout.setContentsMargins(0, 0, 0, 0)
        guide_layout.setSpacing(4)
        self.guide_heading = plain_label(
            self.text_catalog.render("components.upgrade_guide.dialog.guide_heading"),
            self.guide_card,
        )
        guide_layout.addWidget(self.guide_heading)
        self.next_step_label = plain_label(self.guide_card)
        self.next_step_label.setWordWrap(True)
        self.next_step_label.setStyleSheet(themed_style("color:#c9d1d9;font-size:13px;"))
        guide_layout.addWidget(self.next_step_label)
        guide_row.addLayout(guide_layout, 1)
        self.guide_card.hide()
        layout.addWidget(self.guide_card)

        # 保留结构化纯文本摘要供无障碍与行为核对消费，不在界面重复堆叠三行旧标签。
        self.message = plain_label(self)
        self.message.setObjectName("gameDirectoryCleanupMessage")
        self.message.setTextFormat(Qt.PlainText)
        self.message.hide()

        layout.addStretch(1)
        divider = QFrame(self)
        divider.setFixedHeight(1)
        divider.setStyleSheet(themed_style("background:#21262d;border:none;"))
        layout.addWidget(divider)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(10)
        actions.addStretch()
        self.close_button = TextActionButton(self.text_catalog.render("common.close"), self)
        self.close_button.setDefault(True)
        self.close_button.setMinimumWidth(88)
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        self.continue_button = TextActionButton(self.text_catalog.render("ui.settings.init.continue_button"), self)
        self.continue_button.setObjectName("btnNew")
        self.continue_button.setAutoDefault(False)
        self.continue_button.setMinimumWidth(112)
        self.continue_button.clicked.connect(self.accept)
        self.continue_button.hide()
        actions.addWidget(self.continue_button)
        layout.addLayout(actions)

        self._apply_tone("active", "components.cleanup_dialog.badge.running", "components.cleanup_dialog.title.running")
        self.adjustSize()
        fit_dialog_to_available_screen(self, QSize(500, max(self.sizeHint().height(), 210)))

    def _apply_tone(self, tone: str, badge_key: str, title_key: str) -> None:
        catalog = resolve_text_catalog(getattr(self, "text_catalog", None))
        accent = _TONE_ACCENT[tone]
        self.badge.setText(catalog.render(badge_key))
        self.badge.setProperty("tone", tone)
        _repolish(self.badge)
        self.title.setText(catalog.render(title_key))
        self._guide_accent.setStyleSheet(themed_style(f"background:{accent};border:none;border-radius:1px;"))
        self.guide_heading.setStyleSheet(themed_style(f"color:{accent};font-size:11px;font-weight:700;"))

    def begin(self) -> None:
        catalog = resolve_text_catalog(getattr(self, "text_catalog", None))
        self._apply_tone("active", "components.cleanup_dialog.badge.running", "components.cleanup_dialog.title.running")
        self.detail_label.setText(catalog.render("components.cleanup_dialog.running_detail"))
        self.message.setText(catalog.render("ui.settings.begin.message"))
        self.guide_card.hide()
        self.continue_button.hide()
        self.progress.show()
        self.show()
        self.raise_()

    def set_result(self, *, pending: bool, state: str, detail: str) -> None:
        catalog = resolve_text_catalog(getattr(self, "text_catalog", None))
        self.progress.hide()
        if state == "fault":
            tone = "error"
            badge_key = "components.cleanup_dialog.badge.fault"
            title_key = "components.cleanup_dialog.title.fault"
            next_key = "components.cleanup_dialog.next_step.fault"
            status_text = "清理未完成"
        elif not pending:
            tone = "success"
            badge_key = "components.cleanup_dialog.badge.cleaned"
            title_key = "components.cleanup_dialog.title.cleaned"
            next_key = (
                "components.cleanup_dialog.next_step.continue_upgrade"
                if self._continue_upgrade else
                "components.cleanup_dialog.next_step.standalone"
            )
            status_text = "已清理"
        else:
            tone = "warning"
            badge_key = "components.cleanup_dialog.badge.waiting"
            title_key = "components.cleanup_dialog.title.waiting"
            next_key = "components.cleanup_dialog.next_step.waiting"
            status_text = "等待继续清理"

        self._apply_tone(tone, badge_key, title_key)
        self.detail_label.setText(detail)
        next_step = catalog.render(next_key)
        self.next_step_label.setText(next_step)
        self.guide_card.show()
        self.message.setText(catalog.render(
            "ui.settings.set_result.message",
            status=ui_enum_text(catalog, status_text),
            detail=detail,
            next_step=next_step,
        ))
        self.continue_button.setVisible(self._continue_upgrade and not pending and state != "fault")
        self.adjustSize()
        fit_dialog_to_available_screen(self, QSize(500, max(self.sizeHint().height(), 228)))
