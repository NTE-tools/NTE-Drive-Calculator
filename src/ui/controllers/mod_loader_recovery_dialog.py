# 在 Mod Loader 缺失或被安全软件拦截时，展示切换 D3D12 或下载补回指引弹窗。
"""Self-service recovery guidance dialog for missing or AV-blocked Mod Loader."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QHBoxLayout, QVBoxLayout

from src.app.constants import GITHUB_RELEASES_URL, NETDISK_DOWNLOAD_LINKS
from src.app.theme import themed_style
from src.app.window_geometry import fit_dialog_to_available_screen
from src.integrations.components.mod_loader import LOADER_REASON_BLOCKED_BY_SECURITY
from src.ui.common.text_catalog import TextActionButton, plain_label, resolve_text_catalog


def _existing_directory(target: Path) -> Path | None:
    current = target.parent
    for candidate in (current, *current.parents):
        if candidate.is_dir():
            return candidate
    return None


def _open_directory(path: Path) -> None:
    directory = _existing_directory(path)
    if directory is None:
        return
    try:
        os.startfile(str(directory))
    except OSError:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))


def show_mod_loader_recovery_dialog(
    parent,
    *,
    reason: str,
    loader_path: Path,
    on_switch_to_d3d12: Callable[[], None] | None = None,
    on_open_github: Callable[[], None] | None = None,
    on_open_netdisk: Callable[[], None] | None = None,
    open_directory: Callable[[Path], None] | None = None,
    text_catalog=None,
) -> bool:
    """展示 Mod Loader 缺失/被拦处理建议；所有安全操作由用户自行决定，不改系统设置。"""
    catalog = resolve_text_catalog(text_catalog or getattr(parent, "text_catalog", None))
    blocked = reason == LOADER_REASON_BLOCKED_BY_SECURITY
    target_dir = loader_path.parent

    dialog = QDialog(parent)
    dialog.setObjectName("modLoaderRecoveryDialog")
    dialog.setWindowTitle(catalog.render("ui.controllers.loader_recovery.window_title"))
    dialog.setMinimumWidth(640)
    if hasattr(parent, "_current_style_sheet"):
        dialog.setStyleSheet(parent._current_style_sheet())

    switched = False
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 22, 24, 20)
    layout.setSpacing(14)

    # 顶部标题与状态徽章
    header = QVBoxLayout()
    header.setSpacing(6)
    title_row = QHBoxLayout()
    title_row.setSpacing(10)
    title = plain_label(
        catalog.render(
            "ui.controllers.loader_recovery.title_blocked"
            if blocked
            else "ui.controllers.loader_recovery.title_missing"
        )
    )
    title.setStyleSheet(themed_style("font-size:19px;font-weight:700;color:#f0f6fc"))
    status_badge = plain_label(
        catalog.render(
            "ui.controllers.loader_recovery.badge_blocked"
            if blocked
            else "ui.controllers.loader_recovery.badge_missing"
        )
    )
    status_badge.setStyleSheet(themed_style(
        "background:#d2991d22;color:#d2991d;border:1px solid #d2991d;"
        "border-radius:9px;padding:2px 10px;font-size:11px;font-weight:600"
    ))
    title_row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
    title_row.addWidget(status_badge, 0, Qt.AlignmentFlag.AlignVCenter)
    title_row.addStretch()
    header.addLayout(title_row)

    subtitle = plain_label(catalog.render("ui.controllers.loader_recovery.subtitle"))
    subtitle.setWordWrap(True)
    subtitle.setStyleSheet(themed_style("color:#8b949e;font-size:13px"))
    header.addWidget(subtitle)
    layout.addLayout(header)

    # 卡片 1：推荐方案 —— 切换为 D3D12
    d3d_card = QFrame()
    d3d_card.setObjectName("loaderRecoveryRecommendCard")
    d3d_card.setStyleSheet(themed_style(
        "QFrame#loaderRecoveryRecommendCard{"
        "background:#161b22;border:1px solid #2ea043;border-radius:10px}"
    ))
    d3d_row = QHBoxLayout(d3d_card)
    d3d_row.setContentsMargins(16, 14, 16, 14)
    d3d_row.setSpacing(14)
    d3d_text = QVBoxLayout()
    d3d_text.setSpacing(5)
    d3d_head = QHBoxLayout()
    d3d_head.setSpacing(8)
    rec_badge = plain_label(catalog.render("ui.controllers.loader_recovery.recommend_badge"))
    rec_badge.setStyleSheet(themed_style(
        "background:#23863622;color:#3fb950;border:1px solid #3fb950;"
        "border-radius:8px;padding:1px 8px;font-size:11px;font-weight:600"
    ))
    d3d_title = plain_label(catalog.render("ui.controllers.loader_recovery.d3d12_title"))
    d3d_title.setStyleSheet(themed_style("font-size:14px;font-weight:600;color:#f0f6fc"))
    d3d_head.addWidget(rec_badge, 0, Qt.AlignmentFlag.AlignVCenter)
    d3d_head.addWidget(d3d_title, 0, Qt.AlignmentFlag.AlignVCenter)
    d3d_head.addStretch()
    d3d_text.addLayout(d3d_head)
    d3d_desc = plain_label(catalog.render("ui.controllers.loader_recovery.d3d12_desc"))
    d3d_desc.setWordWrap(True)
    d3d_desc.setStyleSheet(themed_style("color:#8b949e;font-size:12px"))
    d3d_text.addWidget(d3d_desc)
    d3d_row.addLayout(d3d_text, 1)

    switch_btn = TextActionButton(catalog.render("ui.controllers.loader_recovery.switch_d3d12_btn"))
    switch_btn.setObjectName("btnPrimary")
    switch_btn.setMinimumHeight(36)
    switch_btn.setDefault(True)

    def handle_switch():
        nonlocal switched
        switched = True
        if callable(on_switch_to_d3d12):
            on_switch_to_d3d12()
        dialog.accept()

    switch_btn.clicked.connect(handle_switch)
    d3d_row.addWidget(switch_btn, 0, Qt.AlignmentFlag.AlignVCenter)
    layout.addWidget(d3d_card)

    # 卡片 2：重新下载并放回当前安装目录
    manual_card = QFrame()
    manual_card.setObjectName("loaderRecoveryManualCard")
    manual_card.setStyleSheet(themed_style(
        "QFrame#loaderRecoveryManualCard{"
        "background:#161b22;border:1px solid #30363d;border-radius:10px}"
    ))
    manual_layout = QVBoxLayout(manual_card)
    manual_layout.setContentsMargins(16, 14, 16, 14)
    manual_layout.setSpacing(12)

    manual_title = plain_label(catalog.render("ui.controllers.loader_recovery.manual_title"))
    manual_title.setStyleSheet(themed_style("font-size:14px;font-weight:600;color:#f0f6fc"))
    manual_layout.addWidget(manual_title)

    def _step_chip(number: str):
        chip = plain_label(number)
        chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip.setFixedSize(20, 20)
        chip.setStyleSheet(themed_style(
            "background:#0d1f35;color:#58a6ff;border:1px solid #58a6ff;"
            "border-radius:10px;font-size:11px;font-weight:700"
        ))
        return chip

    # 步骤 1：从 GitHub 或网盘下载
    step1_row = QHBoxLayout()
    step1_row.setSpacing(10)
    step1_text = QVBoxLayout()
    step1_text.setSpacing(3)
    step1_head = QHBoxLayout()
    step1_head.setSpacing(8)
    step1_head.addWidget(_step_chip("1"))
    step1_title = plain_label(catalog.render("ui.controllers.loader_recovery.step1_title"))
    step1_title.setStyleSheet(themed_style("font-size:13px;font-weight:600;color:#f0f6fc"))
    step1_head.addWidget(step1_title)
    step1_head.addStretch()
    step1_text.addLayout(step1_head)
    step1_desc = plain_label(catalog.render("ui.controllers.loader_recovery.step1_desc"))
    step1_desc.setWordWrap(True)
    step1_desc.setStyleSheet(themed_style("color:#8b949e;font-size:12px;padding-left:28px"))
    step1_text.addWidget(step1_desc)
    step1_row.addLayout(step1_text, 1)

    github_btn = TextActionButton(catalog.render("ui.controllers.loader_recovery.github_btn"))
    github_btn.setObjectName("btnAction")
    github_btn.setAutoDefault(False)
    github_btn.setMinimumHeight(32)

    def open_github():
        if callable(on_open_github):
            on_open_github()
            return
        opener = getattr(parent, "_open_url", None)
        if callable(opener):
            opener(GITHUB_RELEASES_URL)
        else:
            QDesktopServices.openUrl(QUrl(GITHUB_RELEASES_URL))

    github_btn.clicked.connect(open_github)

    netdisk_btn = TextActionButton(catalog.render("settings.page.build_settings_page.netdisk_btn"))
    netdisk_btn.setObjectName("btnAction")
    netdisk_btn.setAutoDefault(False)
    netdisk_btn.setMinimumHeight(32)

    def open_netdisk():
        if callable(on_open_netdisk):
            on_open_netdisk()
            return
        show_netdisk = getattr(parent, "_show_netdisk_download_dialog", None)
        if callable(show_netdisk):
            show_netdisk(NETDISK_DOWNLOAD_LINKS)
            return
        from src.features.settings.support import _show_netdisk_download_dialog
        _show_netdisk_download_dialog(parent, NETDISK_DOWNLOAD_LINKS)

    netdisk_btn.clicked.connect(open_netdisk)
    step1_row.addWidget(github_btn, 0, Qt.AlignmentFlag.AlignVCenter)
    step1_row.addWidget(netdisk_btn, 0, Qt.AlignmentFlag.AlignVCenter)
    manual_layout.addLayout(step1_row)

    # 步骤 2：复制到本机实际目标目录并重新加载（操作按钮右对齐，与步骤 1 按钮列对齐）
    step2_row = QHBoxLayout()
    step2_row.setSpacing(10)
    step2_head = QHBoxLayout()
    step2_head.setSpacing(8)
    step2_head.addWidget(_step_chip("2"), 0, Qt.AlignmentFlag.AlignVCenter)
    step2_title = plain_label(catalog.render("ui.controllers.loader_recovery.step2_title"))
    step2_title.setWordWrap(True)
    step2_title.setStyleSheet(themed_style("font-size:13px;font-weight:600;color:#f0f6fc"))
    step2_head.addWidget(step2_title, 1, Qt.AlignmentFlag.AlignVCenter)
    step2_row.addLayout(step2_head, 1)

    open_dir_btn = TextActionButton(catalog.render("ui.controllers.loader_recovery.open_dir_btn"))
    open_dir_btn.setObjectName("btnAction")
    open_dir_btn.setAutoDefault(False)
    open_dir_btn.setMinimumHeight(32)
    open_dir_btn.clicked.connect(lambda: (open_directory or _open_directory)(loader_path))

    copy_dir_btn = TextActionButton(catalog.render("ui.controllers.loader_recovery.copy_dir_btn"))
    copy_dir_btn.setObjectName("btnAction")
    copy_dir_btn.setAutoDefault(False)
    copy_dir_btn.setMinimumHeight(32)

    step2_row.addWidget(open_dir_btn, 0, Qt.AlignmentFlag.AlignVCenter)
    step2_row.addWidget(copy_dir_btn, 0, Qt.AlignmentFlag.AlignVCenter)
    manual_layout.addLayout(step2_row)

    info_box = QFrame()
    info_box.setObjectName("loaderRecoveryInfoBox")
    info_box.setStyleSheet(themed_style(
        "QFrame#loaderRecoveryInfoBox{"
        "background:#0d1117;border:1px solid #21262d;border-radius:8px}"
    ))
    info_row = QHBoxLayout(info_box)
    info_row.setContentsMargins(14, 11, 14, 11)
    info_row.setSpacing(12)
    key_lbl = plain_label(catalog.render("ui.controllers.loader_recovery.dir_label"))
    key_lbl.setFixedWidth(64)
    key_lbl.setStyleSheet(themed_style("color:#8b949e;font-size:12px"))
    target_dir_text = str(target_dir)
    val_lbl = plain_label(target_dir_text)
    val_lbl.setWordWrap(True)
    val_lbl.setMinimumHeight(20)
    val_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    val_lbl.setStyleSheet(themed_style(
        "color:#c9d1d9;font-family:'Consolas','Cascadia Code',monospace;font-size:12px"
    ))
    feedback_label = plain_label("")
    feedback_label.setStyleSheet(themed_style("color:#3fb950;font-size:12px"))
    feedback_label.setVisible(False)
    info_row.addWidget(key_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
    info_row.addWidget(val_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
    info_row.addWidget(feedback_label, 0, Qt.AlignmentFlag.AlignVCenter)
    manual_layout.addWidget(info_box)

    def copy_dir():
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(target_dir_text)
        feedback_label.setText(catalog.render("ui.controllers.loader_recovery.copied_dir"))
        feedback_label.setVisible(True)
        # 绑定 dialog 作为 owner，窗口销毁后不再触发回调。
        QTimer.singleShot(2000, dialog, lambda: feedback_label.setVisible(False))

    copy_dir_btn.clicked.connect(copy_dir)

    # 步骤 3：复制后再次消失时的杀软白名单/隔离区提示
    av_box = QFrame()
    av_box.setObjectName("loaderRecoveryAvNotice")
    av_box.setStyleSheet(themed_style(
        "QFrame#loaderRecoveryAvNotice{"
        "background:#d2991d22;border:1px solid #d2991d;border-radius:8px}"
    ))
    av_layout = QVBoxLayout(av_box)
    av_layout.setContentsMargins(12, 10, 12, 10)
    av_layout.setSpacing(4)
    av_title = plain_label(catalog.render("ui.controllers.loader_recovery.av_tip_title"))
    av_title.setStyleSheet(themed_style("color:#d2991d;font-size:12px;font-weight:700"))
    av_body = plain_label(catalog.render("ui.controllers.loader_recovery.av_tip_body"))
    av_body.setWordWrap(True)
    av_body.setStyleSheet(themed_style("color:#c9d1d9;font-size:12px"))
    av_layout.addWidget(av_title)
    av_layout.addWidget(av_body)
    manual_layout.addWidget(av_box)

    layout.addWidget(manual_card)

    separator = QFrame()
    separator.setFrameShape(QFrame.Shape.HLine)
    separator.setStyleSheet(themed_style("color:#21262d"))
    layout.addWidget(separator)

    footer = QHBoxLayout()
    footer.setSpacing(10)
    safety_note = plain_label(catalog.render("ui.controllers.loader_recovery.safety_note"))
    safety_note.setStyleSheet(themed_style("color:#6e7681;font-size:11px"))
    footer.addWidget(safety_note)
    footer.addStretch()
    close_btn = TextActionButton(catalog.render("common.close"))
    close_btn.setAutoDefault(False)
    close_btn.setMinimumHeight(34)
    close_btn.clicked.connect(dialog.reject)
    footer.addWidget(close_btn)
    layout.addLayout(footer)

    dialog.adjustSize()
    preferred = dialog.sizeHint().expandedTo(QSize(680, 490))
    fit_dialog_to_available_screen(dialog, preferred)
    dialog.exec()
    return switched
