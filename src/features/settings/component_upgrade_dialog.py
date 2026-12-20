# 展示简洁清晰的组件升级引导弹窗，按阶段突出操作建议并适配三主题。
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from src.ui.common.game_display import joined
from src.app.theme import themed_style
from src.app.window_geometry import fit_dialog_to_available_screen
from src.ui.common.text_catalog import TextActionButton, plain_label, resolve_text_catalog


_STEP_KEYS = (
    "components.upgrade_guide.dialog.step.check",
    "components.upgrade_guide.dialog.step.cleanup",
    "components.upgrade_guide.dialog.step.mode",
    "components.upgrade_guide.dialog.step.deploy",
)

_TONE_ACCENT = {
    "warning": "#d2991d",
    "active": "#58a6ff",
    "success": "#3fb950",
}

# (步骤索引或 None, 语气, 徽章 key, 标题 key, 摘要 key, D3D 建议 key, Loader 建议 key, 主按钮 key)
_STAGE_SPECS: dict[str, tuple[int | None, str, str, str, str, str, str, str]] = {
    "cleanup": (
        1, "warning",
        "components.upgrade_guide.stage.cleanup.badge",
        "components.upgrade_guide.stage.cleanup.title",
        "components.upgrade_guide.stage.cleanup.reason",
        "components.upgrade_guide.stage.cleanup.next_step_d3d",
        "components.upgrade_guide.stage.cleanup.next_step_loader",
        "components.upgrade_guide.stage.cleanup.action",
    ),
    "path": (
        0, "warning",
        "components.upgrade_guide.stage.path.badge",
        "components.upgrade_guide.stage.path.title",
        "components.upgrade_guide.stage.path.reason",
        "components.upgrade_guide.stage.path.next_step",
        "components.upgrade_guide.stage.path.next_step",
        "components.upgrade_guide.stage.path.action",
    ),
    "dps_managed": (
        None, "active",
        "components.upgrade_guide.stage.dps_managed.badge",
        "components.upgrade_guide.stage.dps_managed.title",
        "components.upgrade_guide.stage.dps_managed.reason",
        "components.upgrade_guide.stage.dps_managed.next_step",
        "components.upgrade_guide.stage.dps_managed.next_step",
        "components.upgrade_guide.stage.dps_managed.action",
    ),
    "mode": (
        2, "active",
        "components.upgrade_guide.stage.mode.badge",
        "components.upgrade_guide.stage.mode.title",
        "components.upgrade_guide.stage.mode.reason",
        "components.upgrade_guide.stage.mode.next_step",
        "components.upgrade_guide.stage.mode.next_step",
        "components.upgrade_guide.stage.mode.action",
    ),
    "deploy": (
        3, "active",
        "components.upgrade_guide.stage.deploy.badge",
        "components.upgrade_guide.stage.deploy.title",
        "components.upgrade_guide.stage.deploy.reason",
        "components.upgrade_guide.stage.deploy.next_step_d3d",
        "components.upgrade_guide.stage.deploy.next_step_loader",
        "components.upgrade_guide.stage.deploy.action",
    ),
    "done": (
        4, "success",
        "components.upgrade_guide.stage.done.badge",
        "components.upgrade_guide.stage.done.title",
        "components.upgrade_guide.stage.done.reason",
        "components.upgrade_guide.stage.done.next_step",
        "components.upgrade_guide.stage.done.next_step",
        "components.upgrade_guide.stage.done.action",
    ),
}

_STEP_PILL_STYLES = {
    "done": (
        "color:#3fb950;background:#23863622;border:1px solid #238636;"
        "border-radius:10px;padding:3px 10px;font-size:12px;font-weight:600;"
    ),
    "current": (
        "color:#58a6ff;background:#1f6feb33;border:1px solid #58a6ff;"
        "border-radius:10px;padding:3px 10px;font-size:12px;font-weight:600;"
    ),
    "upcoming": (
        "color:#8b949e;background:transparent;border:1px solid #21262d;"
        "border-radius:10px;padding:3px 10px;font-size:12px;font-weight:500;"
    ),
}


def _repolish(widget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class ComponentUpgradeDialog(QDialog):
    def __init__(self, parent, *, stage: str, method: str,
                 on_action, text_catalog=None):
        super().__init__(parent)
        self.text_catalog = resolve_text_catalog(text_catalog)
        self.setObjectName("componentUpgradeDialog")
        self.setWindowTitle(self.text_catalog.render("components.upgrade_guide.dialog.window_title"))
        self.setWindowModality(Qt.WindowModal)
        self._on_action = on_action
        self._stage = stage

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        self.steps = QFrame(self)
        self.steps.setObjectName("componentUpgradeSteps")
        self.steps.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        steps_row = QHBoxLayout(self.steps)
        steps_row.setContentsMargins(0, 0, 0, 2)
        steps_row.setSpacing(6)
        self._step_pills: list[QLabel] = []
        self._step_lines: list[QFrame] = []
        for idx in range(len(_STEP_KEYS)):
            pill = plain_label(self.steps)
            pill.setAlignment(Qt.AlignCenter)
            pill.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
            steps_row.addWidget(pill)
            self._step_pills.append(pill)
            if idx < len(_STEP_KEYS) - 1:
                line = QFrame(self.steps)
                line.setFixedHeight(1)
                line.setStyleSheet(themed_style("background:#21262d;border:none;"))
                steps_row.addWidget(line, 1)
                self._step_lines.append(line)
        layout.addWidget(self.steps)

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
        self.title.setObjectName("componentUpgradeTitle")
        self.title.setStyleSheet(themed_style("color:#f0f6fc;font-size:17px;font-weight:700;"))
        title_row.addWidget(self.title, 1, Qt.AlignVCenter)
        header.addLayout(title_row)
        self.reason = plain_label(self)
        self.reason.setObjectName("componentUpgradeSummary")
        self.reason.setWordWrap(True)
        self.reason.setStyleSheet(themed_style("color:#8b949e;font-size:13px;"))
        header.addWidget(self.reason)
        layout.addLayout(header)

        self.guide_card = QFrame(self)
        self.guide_card.setObjectName("componentUpgradeGuideCard")
        self.guide_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.guide_card.setStyleSheet(themed_style(
            "QFrame#componentUpgradeGuideCard{background:#161b22;border:1px solid #21262d;border-radius:8px;}"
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
        self.guide_heading.setObjectName("componentUpgradeGuideHeading")
        guide_layout.addWidget(self.guide_heading)
        self.next_step = plain_label(self.guide_card)
        self.next_step.setWordWrap(True)
        self.next_step.setStyleSheet(themed_style("color:#c9d1d9;font-size:13px;"))
        guide_layout.addWidget(self.next_step)
        guide_row.addLayout(guide_layout, 1)
        layout.addWidget(self.guide_card)

        layout.addStretch(1)
        divider = QFrame(self)
        divider.setFixedHeight(1)
        divider.setStyleSheet(themed_style("background:#21262d;border:none;"))
        layout.addWidget(divider)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(10)
        actions.addStretch()
        self.cancel = TextActionButton(self.text_catalog.render("ui.settings.init.cancel"), self)
        self.cancel.setDefault(True)
        self.cancel.setMinimumWidth(88)
        self.cancel.clicked.connect(self.reject)
        actions.addWidget(self.cancel)
        self.action = QPushButton(self)
        self.action.setObjectName("btnNew")
        self.action.setMinimumWidth(104)
        self.action.clicked.connect(self._act)
        actions.addWidget(self.action)
        layout.addLayout(actions)

        self.show_stage(stage, method=method)
        self.adjustSize()
        fit_dialog_to_available_screen(self, QSize(500, max(self.sizeHint().height(), 236)))

    def show_stage(self, stage: str, *, method: str) -> None:
        self._stage = stage
        catalog = resolve_text_catalog(getattr(self, "text_catalog", None))
        step_index, tone, badge_key, title_key, reason_key, d3d_key, loader_key, action_key = _STAGE_SPECS[stage]

        self.steps.setVisible(step_index is not None)
        if step_index is not None:
            for pos, (pill, key) in enumerate(zip(self._step_pills, _STEP_KEYS)):
                label = catalog.render(key)
                if pos < step_index:
                    pill.setText(joined("", ("✓ ", label)))
                    pill.setStyleSheet(themed_style(_STEP_PILL_STYLES["done"]))
                elif pos == step_index:
                    pill.setText(joined("", (f"{pos + 1} ", label)))
                    pill.setStyleSheet(themed_style(_STEP_PILL_STYLES["current"]))
                else:
                    pill.setText(joined("", (f"{pos + 1} ", label)))
                    pill.setStyleSheet(themed_style(_STEP_PILL_STYLES["upcoming"]))
            for pos, line in enumerate(self._step_lines):
                color = "#238636" if pos < step_index else "#21262d"
                line.setStyleSheet(themed_style(f"background:{color};border:none;"))

        accent = _TONE_ACCENT[tone]
        self.badge.setText(catalog.render(badge_key))
        self.badge.setProperty("tone", tone)
        _repolish(self.badge)
        self.title.setText(catalog.render(title_key))
        self.reason.setText(catalog.render(reason_key))
        self._guide_accent.setStyleSheet(themed_style(
            f"background:{accent};border:none;border-radius:1px;"
        ))
        self.guide_heading.setStyleSheet(themed_style(
            f"color:{accent};font-size:11px;font-weight:700;"
        ))
        next_key = loader_key if method == "loader" else d3d_key
        self.next_step.setText(catalog.render(next_key))

        self.cancel.setVisible(stage != "done")
        self.action.setObjectName("btnPrimary" if stage == "done" else "btnNew")
        _repolish(self.action)
        self.action.setText(catalog.render(action_key))

    def _act(self) -> None:
        # 显式按钮交给引导 owner；仅展示阶段不执行清理或部署。
        stage = self._stage
        self.accept()
        self._on_action(stage)
