# 持有队伍页和当前编辑弹窗；账号切换撤销旧草稿，失败保留可重试编辑内容。
from concurrent.futures import CancelledError
from src.domain.localization.catalog import localized_text
from src.ui.common.text_catalog import resolve_text_catalog, set_button_text
import sqlite3

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from src.features.teams.editor import TeamEditor
from src.features.teams.graduation.axis_graduation_controller import TeamAxisGraduationController
from src.features.teams.graduation.axis_graduation_dialog import TeamAxisGraduationDialog
from src.features.teams.page import TeamPage
from src.services.teams.management import TeamSessionExpired
from src.domain.teams.report_matching import MatchStatus
from src.features.teams.report_matching.report_match_controller import ReportMatchController
from src.features.teams.report_matching.report_match_dialog import TeamReportMatchDialog
from src.features.teams.overview_controller import TeamOverviewController


class TeamController(QObject):
    def __init__(self, *, service_provider, matching_service_provider=None,
                 overview_service_provider=None, axis_graduation_service_provider=None,
                 calculation_service_provider=None, calculate_team=None, parent=None, catalog=None):
        super().__init__(parent)
        self.text_catalog = resolve_text_catalog(catalog)
        self._catalog = catalog
        self._service_provider = service_provider
        self._matching_service_provider = matching_service_provider
        self._calculation_service_provider, self._calculate_team = calculation_service_provider, calculate_team
        self.page = TeamPage(parent, catalog=catalog)
        self._overview = (TeamOverviewController(service_provider=overview_service_provider, page=self.page, parent=self)
                          if overview_service_provider is not None else None)
        self.axis_graduation = (TeamAxisGraduationController(service_provider=axis_graduation_service_provider, parent=self)
                                if axis_graduation_service_provider is not None else None)
        self._teams = {}
        self._dialog = None
        self._match_dialog = None
        self._graduation_dialog = None
        self._roles = {}
        self._loaded_roles = ()
        self._loaded_roles_owner = None
        self._has_loaded = False
        self._loader = ReportMatchController(self)
        self._loader.result.connect(self._on_async_loaded)
        self._loader.error.connect(self._on_async_error)
        self.page.create_requested.connect(self.create)
        self.page.edit_requested.connect(self.edit)
        self.page.delete_requested.connect(self.delete)
        self.page.graduation_requested.connect(self.open_graduation)
        self.page.calculation_requested.connect(self.calculate)
        if self.axis_graduation is not None:
            self.axis_graduation.display_ready.connect(self._graduation_display)
            self.axis_graduation.history_ready.connect(self._graduation_history)
            if self._overview is not None:
                self._overview.source_changed.connect(self.axis_graduation.invalidate_current)

    @staticmethod
    def _service_identity(service):
        return (getattr(service, "account_id", None), getattr(service, "database_path", None))

    def _load_with_service(self, service, *, cancelled=lambda: False):
        if hasattr(service, "load_page_data"):
            teams, roles, role_error = service.load_page_data(cancelled=cancelled)
        else:
            teams = service.list_teams()
            try:
                roles, role_error = service.roles(), ""
            except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
                roles, role_error = (), str(error)
            service.checkpoint()
        return service, teams, roles, role_error

    def _apply_loaded(self, service, teams, roles, role_error):
        service.checkpoint()
        warning = (
            localized_text(
                getattr(self, 'text_catalog', None),
                'auto.features.teams.controller.refresh.f2f5c8705',
                '角色资料暂不可用：{error}。已保存队伍仍保留。',
                error=f'{role_error}',
            )
            if role_error
            else ""
        )
        self._teams = {team.team_id: team for team in teams}
        self._roles = {role.character_id: role.name for role in roles}
        self._has_loaded = True
        if roles and not role_error:
            self._loaded_roles = tuple(roles)
            self._loaded_roles_owner = self._service_identity(service)
        self.page.show_teams(teams, roles)
        if self.axis_graduation is not None and self.axis_graduation.team is not None:
            current_team = self._teams.get(self.axis_graduation.team.team_id)
            if current_team is None:
                self.axis_graduation.reset_account()
            elif current_team != self.axis_graduation.team:
                self.axis_graduation.set_team(current_team)
            elif self.axis_graduation.can_check_validity and not self.axis_graduation.is_running():
                # 返回队伍页只撤销“仍是当前”的展示断言；不为刷新页面启动分析或重新搜索。
                self.axis_graduation.mark_unverified()
        if self.axis_graduation is not None and self.axis_graduation.team in teams:
            display = self.axis_graduation.display or (self.axis_graduation.history.display if self.axis_graduation.history else None)
            if display is not None:
                self.page.show_axis_graduation(self.axis_graduation.team, display)
        if self._overview is not None:
            self._overview.refresh(teams)
        if warning:
            self.page.status.setText(warning)
        return not warning

    def _on_async_loaded(self, payload):
        service, teams, roles, role_error = payload
        try:
            self._apply_loaded(service, teams, roles, role_error)
        except (TeamSessionExpired, CancelledError):
            return
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
            self._on_async_error(str(error))

    def _on_async_error(self, message):
        self.page._filter()
        self.page.status.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.teams.refresh.status', error=f'{message}'))

    def refresh_async(self):
        """切入队伍页时在后台读取队伍与角色目录，避免阻塞 UI 主线程。"""
        try:
            service = self._service_provider()
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
            self._on_async_error(str(error))
            return
        if not self._has_loaded and not self._teams:
            self.page.empty.hide()

        def task(cancelled, _publish):
            try:
                return self._load_with_service(service, cancelled=cancelled)
            except TeamSessionExpired as exc:
                raise CancelledError(str(exc)) from exc

        self._loader.submit(task)

    def refresh(self):
        self._loader.cancel()
        try:
            service, teams, roles, role_error = self._load_with_service(self._service_provider())
            return self._apply_loaded(service, teams, roles, role_error)
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
            self.page.status.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.teams.refresh.status', error=f'{error}'))
            return False

    def create(self):
        self._edit(None)

    def calculate(self, team_id):
        team = self._teams.get(team_id)
        if team is not None and self._calculate_team is not None and self._calculation_service_provider is not None:
            self._calculate_team(team, self._calculation_service_provider())

    def edit(self, team_id):
        team = self._teams.get(team_id)
        if team is not None:
            self._edit(team)

    def _edit(self, team):
        if self._dialog is not None:
            self._dialog.raise_()
            return
        service = self._service_provider()
        try:
            service.checkpoint()
            if (self._loaded_roles and getattr(service, "_role_loader", None) is None
                    and self._loaded_roles_owner == self._service_identity(service)):
                roles = self._loaded_roles
            else:
                roles = service.roles()
            dialog = TeamEditor(roles=roles, team=team, parent=self.page, catalog=self._catalog)
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
            self.page.status.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.teams.edit.status', error=f'{error}'))
            return
        self._dialog = dialog

        def save():
            try:
                service.save(dialog.draft(), existing=team)
            except TeamSessionExpired:
                dialog.reject()
                return
            except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
                dialog.error.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.teams.save.error', error=f'{error}'))
                return
            dialog.accept()
            if self.refresh():
                self.page.status.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.teams.save.status'))

        def finished(_result):
            self._dialog = None
            dialog.deleteLater()

        dialog.save_requested.connect(save)
        dialog.finished.connect(finished)
        dialog.open()

    def delete(self, team_id):
        team = self._teams.get(team_id)
        if team is None:
            return
        service = self._service_provider()
        catalog = resolve_text_catalog(getattr(self, 'text_catalog', None))
        box = QMessageBox(QMessageBox.Warning, catalog.render('teams.menu.delete'),
                          catalog.render('ui.teams.delete.confirm', name=f'{team.name}'),
                          QMessageBox.Yes | QMessageBox.Cancel, self.page)
        box.setTextFormat(Qt.PlainText)
        box.setTextFormat(Qt.PlainText)
        set_button_text(box.button(QMessageBox.Yes), resolve_text_catalog(getattr(self, 'text_catalog', None)).render('teams.menu.delete'))
        set_button_text(box.button(QMessageBox.Cancel), resolve_text_catalog(getattr(self, 'text_catalog', None)).render('common.cancel'))
        box.setDefaultButton(QMessageBox.Cancel)
        QApplication.beep()
        result = box.exec()
        box.deleteLater()
        if result != QMessageBox.Yes:
            return
        try:
            service.delete(team)
            if self.refresh():
                self.page.status.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.teams.delete.status'))
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
            self.page.status.setText(resolve_text_catalog(getattr(self, 'text_catalog', None)).render('ui.teams.delete.status_2', error=f'{error}'))

    def reset_account(self):
        self.deactivate()
        if self.axis_graduation is not None:
            self.axis_graduation.reset_account()
        if self._overview is not None:
            self._overview.reset_account()
        if self._dialog is not None:
            self._dialog.reject()
        self._teams.clear()
        self._roles.clear()
        self._loaded_roles = ()
        self._loaded_roles_owner = None
        self._has_loaded = False
        self.page.clear_account()

    def _graduation_display(self, display):
        team = self.axis_graduation.team
        if team is not None:
            self.page.show_axis_graduation(team, display)

    def _graduation_history(self, view):
        team = self._teams.get(view.team_id)
        display = self.axis_graduation.display or view.display
        if team is not None and display is not None:
            self.page.show_axis_graduation(team, display)

    def open_graduation(self, team_id):
        team = self._teams.get(team_id)
        if team is None or self.axis_graduation is None:
            return
        if self._graduation_dialog is not None:
            self._graduation_dialog.raise_()
            return
        dialog = TeamAxisGraduationDialog(owner=self.axis_graduation, team=team, parent=self.page, catalog=self._catalog, roles=self._roles)
        dialog.axis_requested.connect(lambda: self.match_reports(team_id))
        self._graduation_dialog = dialog
        def finished(_result):
            self._graduation_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(finished)
        dialog.open()

    def plans_saved(self, event):
        if self.axis_graduation is not None:
            self.axis_graduation.plans_saved(event)
        if self._overview is not None:
            self._overview.plans_saved(event)

    def match_reports(self, team_id):
        """仅供毕业率选轴使用；战报增强配置由计算页持有。"""
        team = self._teams.get(team_id)
        if team is None or self._matching_service_provider is None:
            return
        if self._match_dialog is not None:
            self._match_dialog.raise_()
            return
        owner = self._graduation_dialog
        if owner is None:
            return
        dialog = TeamReportMatchDialog(service=self._matching_service_provider(), team=team,
            names=self._roles, initial_range=owner.reference_axis, parent=owner, catalog=self._catalog)
        dialog.setModal(True)
        owner.attach_axis_picker(dialog)
        self._match_dialog = dialog
        def finished(result):
            self._match_dialog = None
            selection = dialog.selection
            dialog.deleteLater()
            if result == QDialog.Accepted:
                if (self._graduation_dialog is owner and self._teams.get(team_id) == team and selection is not None
                        and selection.team == team and selection.status == MatchStatus.MATCHED):
                    owner.set_reference_axis(selection.candidate.range)
        dialog.finished.connect(finished)
        dialog.open()

    def deactivate(self):
        self._loader.cancel()
        if self._graduation_dialog is not None:
            self._graduation_dialog.reject()
        if self.axis_graduation is not None and self.axis_graduation.is_running():
            self.axis_graduation.cancel()
        if self._overview is not None:
            self._overview.deactivate()
        if self._match_dialog is not None:
            self._match_dialog.reject()

    def is_running(self):
        return (self._loader.is_running()
                or self.axis_graduation is not None and self.axis_graduation.is_running()
                or self._match_dialog is not None and self._match_dialog.is_running()
                or self._overview is not None and self._overview.is_running())
