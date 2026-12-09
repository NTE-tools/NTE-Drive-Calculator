# 在页面已显示的固定库存上后台统计仓库分，不生成规则、建议或游戏操作。
from src.observability.stage_timings import timed_call
from concurrent.futures import CancelledError
from pathlib import Path

from src.services.inventory.recommendation.warehouse_quality_assessment import assess_quality
from src.services.inventory.recommendation.warehouse_recommendation_preview import file_identity, post_config
from src.services.identification.matching_settings import MatchingSettingsService
from src.domain.equipment.eligibility.management_settings import MatchingScope
from src.integrations.static_catalog.warehouse_staging import warehouse_staging
from src.services.characters.workshop_weight_template_service import configured_workshop_weight_template_file
from src.services.inventory.recommendation.warehouse_calculation_inputs import freeze_warehouse_calculation_inputs
from src.storage.sqlite.inventory.warehouse_recommendation_inputs import recommendation_account_identity


def read_warehouse_quality(request, snapshot_id, cancel_check, *, timings=None, staging=None):
    def checkpoint():
        if cancel_check():
            raise CancelledError('仓库评分已取消')
    checkpoint()
    database = request.database_path
    static, config_dir = Path(request.scoring_database_path), Path(request.config_dir)
    files = (static,static.with_name('manifest.json'),config_dir/'stats.json')
    template = configured_workshop_weight_template_file()
    if template is not None and template.is_file():
        files += (template,)
    identity, version = recommendation_account_identity(database), file_identity(files)
    settings = post_config(database)
    matching = MatchingSettingsService(database, scope=MatchingScope.WAREHOUSE).load()
    with warehouse_staging(config_dir, staging).freeze(
        static, files[2], cancel_check=cancel_check, timings=timings, phase="quality",
    ) as workspace:
        frozen = timed_call(timings, "quality.freeze", freeze_warehouse_calculation_inputs, database,
            workspace.static, workspace.config, snapshot_id=snapshot_id,
            cancel_check=cancel_check, timings=timings)
        data = frozen.values()
        if frozen.account_identity != identity or data['config'] != settings or data['matching'] != matching:
            raise ValueError('评分输入已变化，请刷新仓库重试')
        checkpoint()
        quality=assess_quality(frozen,workspace.static,workspace.config,matching,cancel_check,
            preserve_rules=settings['preserve_rules'],timings=timings)
    checkpoint()
    if (recommendation_account_identity(database)!=identity or file_identity(files)!=version
            or post_config(database)!=settings or MatchingSettingsService(database, scope=MatchingScope.WAREHOUSE).load()!=matching):
        raise ValueError('评分期间资料或规则已变化，请刷新仓库重试')
    return quality
