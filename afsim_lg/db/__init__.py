"""MySQL 持久层：ORM 模型、引擎管理、方案仓储与存量目录同步。

运行索引和文档修订独立存储，不参与生成与验收。
文档保存依赖数据库，CLI 生成仍可独立使用。
"""

from afsim_lg.db.engine import (
    configured_url,
    dispose_all,
    ensure_database,
    get_engine,
    get_session_factory,
    init_schema,
    probe,
    recovering_schema_error,
    session_scope,
)
from afsim_lg.db.models import (
    Base,
    Scenario,
    ScenarioCheck,
    ScenarioEvent,
    ScenarioPlatform,
    ScenarioTask,
)
from afsim_lg.db.repository import (
    MAX_EVENTS,
    delete_scenario,
    event_row,
    event_type_counts,
    get_scenario,
    get_task,
    import_run,
    list_checks,
    list_events,
    list_platforms,
    list_scenarios,
    list_tasks,
    patch_scenario,
    payload_from_run,
    save_task,
    scenario_detail,
    scenario_summary,
    upsert_scenario,
)
from afsim_lg.db.sync import scan_runs, sync_runs

__all__ = [
    "MAX_EVENTS",
    "Base",
    "Scenario",
    "ScenarioCheck",
    "ScenarioEvent",
    "ScenarioPlatform",
    "ScenarioTask",
    "configured_url",
    "delete_scenario",
    "dispose_all",
    "ensure_database",
    "event_row",
    "event_type_counts",
    "get_engine",
    "get_scenario",
    "get_session_factory",
    "get_task",
    "import_run",
    "init_schema",
    "list_checks",
    "list_events",
    "list_platforms",
    "list_scenarios",
    "list_tasks",
    "patch_scenario",
    "payload_from_run",
    "probe",
    "recovering_schema_error",
    "save_task",
    "scan_runs",
    "scenario_detail",
    "scenario_summary",
    "session_scope",
    "sync_runs",
    "upsert_scenario",
]
