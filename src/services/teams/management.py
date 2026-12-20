# 编排账号队伍管理，所有提交复核冻结账号和代次，角色目录只提供显示与身份校验。
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext
from pathlib import Path
import sqlite3

from src.domain.teams.models import Team, TeamDraft, TeamRole
from src.services.official_role.page import load_official_role_index
from src.storage.sqlite.user_data_dao import UserDataDao


class TeamSessionExpired(RuntimeError):
    pass


class TeamService:
    def __init__(self, *, account_id, database_path, static_database_path, asset_root,
                 context_is_current, role_loader=None):
        self.account_id = account_id
        self.database_path = Path(database_path)
        self.static_database_path = static_database_path
        self.asset_root = asset_root
        self._is_current = context_is_current
        self._role_loader = role_loader

    def checkpoint(self, cancelled=lambda: False):
        if cancelled():
            raise CancelledError("队伍页面读取已取消")  # ui-text: internal
        if not self._is_current():
            raise TeamSessionExpired("账号已切换，请重新打开队伍")

    @contextmanager
    def _database(self, *, write=False, cancelled=lambda: False):
        self.checkpoint(cancelled)
        if write:
            with UserDataDao(self.database_path) as dao:
                with dao.write_transaction():
                    if dao.profile()["account_id"] != self.account_id:
                        raise TeamSessionExpired("队伍与当前账号不一致")
                    yield dao
                    # 包括提交前代次复核；异常使本次外层事务整体回滚。
                    self.checkpoint(cancelled)
            return
        try:
            with UserDataDao.read_only(self.database_path, cancel_check=cancelled) as dao:
                if dao.profile()["account_id"] != self.account_id:
                    raise TeamSessionExpired("队伍与当前账号不一致")
                yield dao
                self.checkpoint(cancelled)
        except sqlite3.OperationalError:
            self.checkpoint(cancelled)
            raise

    def list_teams(self):
        with self._database() as dao:
            return dao.list_teams()

    def roles(self, *, user_dao=None, static_read_unit=None, cancelled=lambda: False) -> tuple[TeamRole, ...]:
        self.checkpoint(cancelled)
        if self._role_loader:
            result = tuple(self._role_loader())
        else:
            dao_context = nullcontext(user_dao) if user_dao is not None else self._database(cancelled=cancelled)
            with dao_context as dao:
                rows = load_official_role_index(
                    self.database_path,
                    static_database_path=self.static_database_path,
                    asset_root=self.asset_root,
                    static_read_unit=static_read_unit,
                    user_read_unit=dao,
                )
                result = tuple(TeamRole(int(row["character_id"]), str(row["name_zh"]),
                                        str(row.get("icon_path") or ""), icon_note=str(row.get('icon_note') or '')) for row in rows)
                known = {role.character_id for role in result}
                result += tuple(TeamRole(int(row["character_id"]), row["name_zh"], custom=True)
                                for row in dao.list_custom_characters() if row["character_id"] not in known)
        self.checkpoint(cancelled)
        return result

    def load_page_data(self, *, cancelled=lambda: False) -> tuple[tuple[Team, ...], tuple[TeamRole, ...], str]:
        """在单次账号只读快照内同时加载队伍与角色目录，避免重复开库。"""
        with self._database(cancelled=cancelled) as dao:
            teams = dao.list_teams()
            if self._role_loader is not None:
                role_error = ""
                try:
                    roles = self.roles(cancelled=cancelled)
                except (TeamSessionExpired, CancelledError):
                    raise
                except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
                    roles, role_error = (), str(error)
                return teams, roles, role_error
            role_error = ""
            try:
                roles = self.roles(user_dao=dao, cancelled=cancelled)
            except (TeamSessionExpired, CancelledError):
                raise
            except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
                roles, role_error = (), str(error)
            return teams, roles, role_error

    def save(self, draft: TeamDraft, *, existing: Team | None = None):
        draft = draft.validated()
        allowed = {role.character_id for role in self.roles()}
        with self._database(write=True) as dao:
            # 历史成员暂时不在目录时仍保留身份，允许改名或主动移除，不静默丢失。
            previous = next((row for row in dao.list_teams() if existing and row.team_id == existing.team_id), None)
            if previous:
                allowed.update(previous.character_ids)
            if not set(draft.character_ids) <= allowed:
                raise ValueError("所选角色已不在当前目录，请重新选择")
            return dao.save_team(draft, existing=existing)

    def delete(self, team: Team):
        with self._database(write=True) as dao:
            dao.delete_team(team)
