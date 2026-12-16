"""S2-1 单机环境诊断测试：应用层检查、脱敏摘要、CLI `doctor` 与 Web 诊断接口。

全部使用临时路径 + monkeypatch 替身，不依赖真实 Ollama、MySQL 或 mission.exe。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from afsim_lg.application import env_check
from afsim_lg.application.env_check import (
    EnvCheckReport,
    EnvConfigSummary,
    _check_runs_dir,
    _model_present,
    collect_env_report,
    format_env_report,
    redact_url_credentials,
)
from afsim_lg.config import get_settings

GIB = 1024 ** 3


def make_settings(tmp_path: Path, **overrides):
    """构造全部指向临时目录的配置快照。"""
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    afsim_home = project_root / "afsim2.9en"
    afsim_bin = afsim_home / "bin"
    workspace_root = project_root / "workspace"
    values = dict(
        project_root=project_root,
        afsim_home=afsim_home,
        afsim_bin=afsim_bin,
        mission_exe=afsim_bin / "mission.exe",
        ollama_host="http://127.0.0.1:11434",
        llm_model="qwen2.5-coder-7b",
        behavior_llm_model="qwen2.5-coder-7b",
        embed_model="bge-m3",
        chroma_dir=project_root / "data" / "chroma",
        corpus_root=project_root / "afsim-tools",
        references_root=None,
        rag_dir=project_root / "data" / "rag",
        rag_backend="fts",
        workspace_root=workspace_root,
        runs_dir=workspace_root / "runs",
        model_backend="ollama",
        web_dist=project_root / "web" / "dist",
        web_max_workers=1,
        db_url="",
        cesium_token="",
        native_json_schema=False,
        requirement_spec_mode="off",
        corpus_collection="afsim_corpus",
        db_host="127.0.0.1",
        db_port=3306,
        db_name="afsim_bs_db",
        db_user="root",
        model_budget_sec=None,
    )
    values.update(overrides)
    return replace(get_settings(), **values)


def prepare_ready_env(settings) -> None:
    """在临时配置下准备齐全的目录与关键文件。"""
    settings.mission_exe.parent.mkdir(parents=True, exist_ok=True)
    settings.mission_exe.write_text("exe", encoding="utf-8")
    settings.web_dist.mkdir(parents=True, exist_ok=True)
    (settings.web_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    settings.runs_dir.mkdir(parents=True, exist_ok=True)
    specs = settings.project_root / "equip_data" / "equipment_specs.jsonl"
    specs.parent.mkdir(parents=True, exist_ok=True)
    specs.write_text("{}\n", encoding="utf-8")
    catalog_dir = settings.project_root / "data" / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)
    (catalog_dir / "platforms.compiled.json").write_text("{}", encoding="utf-8")
    (catalog_dir / "weapons.compiled.json").write_text("{}", encoding="utf-8")
    settings.corpus_root.mkdir(parents=True, exist_ok=True)


def ok_database() -> dict:
    return {
        "key": "database",
        "label": "数据库",
        "status": "ok",
        "summary": "已连接",
        "detail": "connected",
        "advice": "",
        "data": {"configured": True, "reachable": True},
    }


def install_ready_probes(monkeypatch, *, free_gib: float = 50.0, total_gib: float = 200.0):
    """让 Python/Ollama/磁盘/目录可写探测返回健康结果。"""
    monkeypatch.setattr(env_check, "_probe_writable", lambda directory: (True, ""))
    monkeypatch.setattr(
        env_check,
        "_python_facts",
        lambda: {
            "version": (3, 12, 9),
            "executable": r"D:\proj\.venv\Scripts\python.exe",
            "prefix": r"D:\proj\.venv",
            "in_venv": True,
        },
    )
    monkeypatch.setattr(
        env_check,
        "_fetch_ollama_models",
        lambda host, timeout: ["qwen2.5-coder-7b:latest", "bge-m3:latest"],
    )
    monkeypatch.setattr(
        env_check,
        "_disk_usage",
        lambda path: SimpleNamespace(free=int(free_gib * GIB), total=int(total_gib * GIB)),
    )


@pytest.fixture(autouse=True)
def _no_secret_env(monkeypatch: pytest.MonkeyPatch):
    """屏蔽宿主环境凭据与本地私密文件，保证脱敏与配置摘要断言可重复。"""
    for name in ("AFSIM_DB_URL", "AFSIM_CESIUM_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    import afsim_lg.config as config_mod

    monkeypatch.setattr(config_mod, "_local_config", lambda name: {})
    monkeypatch.setattr(config_mod, "_secret_text", lambda name: "")


def test_all_checks_ok(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    report = collect_env_report(settings, database=ok_database())

    assert report.status == "ok"
    assert [item.key for item in report.checks] == [
        "python",
        "frontend",
        "afsim",
        "models",
        "runs_dir",
        "assets",
        "database",
    ]
    assert all(item.status == "ok" for item in report.checks), report.model_dump()
    assert report.summary.startswith("环境诊断通过")
    assert report.config.db_configured is False
    assert report.config.cesium_token_configured is False
    assert report.config.llm_model == "qwen2.5-coder-7b"
    # 可写性探针不遗留临时文件
    assert list(settings.runs_dir.iterdir()) == []


def test_python_version_and_venv_status(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    monkeypatch.setattr(
        env_check,
        "_python_facts",
        lambda: {
            "version": (3, 11, 8),
            "executable": "python.exe",
            "prefix": "C:/Python311",
            "in_venv": False,
        },
    )
    report = collect_env_report(settings, database=ok_database())
    python_item = report.checks[0]
    assert python_item.status == "fail"
    assert "低于要求" in python_item.summary
    assert "Python 3.12" in python_item.advice
    assert report.status == "fail"

    monkeypatch.setattr(
        env_check,
        "_python_facts",
        lambda: {"version": (3, 12, 9), "executable": "python.exe", "prefix": "C:/Python312", "in_venv": False},
    )
    report = collect_env_report(settings, database=ok_database())
    python_item = report.checks[0]
    assert python_item.status == "warn"
    assert "未在虚拟环境中运行" in python_item.summary
    assert ".venv" in python_item.advice
    assert report.status == "warn"


def test_frontend_missing_and_incomplete(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    index = settings.web_dist / "index.html"

    index.unlink()
    report = collect_env_report(settings, database=ok_database())
    frontend = report.checks[1]
    assert frontend.status == "warn"
    assert "缺少 index.html" in frontend.summary
    assert "npm.cmd run build" in frontend.advice

    settings.web_dist.rmdir()
    report = collect_env_report(settings, database=ok_database())
    frontend = report.checks[1]
    assert frontend.status == "warn"
    assert "尚未生成" in frontend.summary


def test_afsim_missing_and_not_executable(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    settings.mission_exe.unlink()
    report = collect_env_report(settings, database=ok_database())
    afsim = report.checks[2]
    assert afsim.status == "fail"
    assert "未找到" in afsim.summary
    assert "AFSIM_HOME" in afsim.advice
    assert report.status == "fail"

    settings.mission_exe.write_text("exe", encoding="utf-8")
    monkeypatch.setattr(env_check.os, "access", lambda path, mode: False)
    report = collect_env_report(settings, database=ok_database())
    afsim = report.checks[2]
    assert afsim.status == "fail"
    assert "不可执行" in afsim.summary
    assert afsim.data["exists"] is True and afsim.data["executable"] is False


def test_models_unreachable_missing_and_fake_backend(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    def boom(host, timeout):
        raise RuntimeError("ConnectError: connection refused")

    monkeypatch.setattr(env_check, "_fetch_ollama_models", boom)
    report = collect_env_report(settings, database=ok_database())
    models = report.checks[3]
    assert models.status == "fail"
    assert "不可达" in models.summary
    assert "ConnectError" in models.detail
    assert "ollama" in models.advice
    assert models.data["reachable"] is False

    monkeypatch.setattr(env_check, "_fetch_ollama_models", lambda host, timeout: ["other-model:latest"])
    report = collect_env_report(settings, database=ok_database())
    models = report.checks[3]
    assert models.status == "fail"
    assert "缺少生成模型 qwen2.5-coder-7b" in models.summary
    assert "ollama pull qwen2.5-coder-7b" in models.advice
    assert models.data["missing"] == ["qwen2.5-coder-7b"]

    # 生成模型存在、独立配置的行为模型缺失 → warn
    settings = make_settings(
        tmp_path,
        behavior_llm_model="qwen2.5-coder-14b",
    )
    prepare_ready_env(settings)
    monkeypatch.setattr(env_check, "_fetch_ollama_models", lambda host, timeout: ["qwen2.5-coder-7b:latest"])
    report = collect_env_report(settings, database=ok_database())
    models = report.checks[3]
    assert models.status == "warn"
    assert "缺少行为模型 qwen2.5-coder-14b" in models.summary
    assert models.data["missing"] == ["qwen2.5-coder-14b"]

    # 带标签的模型名匹配
    monkeypatch.setattr(env_check, "_fetch_ollama_models", lambda host, timeout: ["qwen2.5-coder-7b:latest"])
    ok_settings = make_settings(tmp_path)
    prepare_ready_env(ok_settings)
    report = collect_env_report(ok_settings, database=ok_database())
    assert report.checks[3].status == "ok"

    # 同时缺少生成模型与独立配置的行为模型：missing 与 advice 均列出两者
    both_settings = make_settings(
        tmp_path,
        llm_model="qwen2.5-coder-7b",
        behavior_llm_model="qwen2.5-coder-14b",
    )
    prepare_ready_env(both_settings)
    monkeypatch.setattr(env_check, "_fetch_ollama_models", lambda host, timeout: ["other-model:latest"])
    report = collect_env_report(both_settings, database=ok_database())
    models = report.checks[3]
    assert models.status == "fail"
    assert "缺少生成模型 qwen2.5-coder-7b" in models.summary
    assert "行为模型 qwen2.5-coder-14b" in models.summary
    assert models.data["missing"] == ["qwen2.5-coder-7b", "qwen2.5-coder-14b"]
    assert "ollama pull qwen2.5-coder-7b" in models.advice
    assert "ollama pull qwen2.5-coder-14b" in models.advice

    # 无冒号模型名不误命中其它标签（qwen2.5 不可命中 qwen2.5:3b）
    tag_settings = make_settings(
        tmp_path,
        llm_model="qwen2.5",
        behavior_llm_model="qwen2.5",
    )
    prepare_ready_env(tag_settings)
    monkeypatch.setattr(env_check, "_fetch_ollama_models", lambda host, timeout: ["qwen2.5:3b"])
    report = collect_env_report(tag_settings, database=ok_database())
    models = report.checks[3]
    assert models.status == "fail"
    assert "缺少生成模型 qwen2.5" in models.summary
    assert models.data["missing"] == ["qwen2.5"]

    # 离线替身 fake：跳过 Ollama 检测
    fake_settings = make_settings(tmp_path, model_backend="fake")
    prepare_ready_env(fake_settings)
    report = collect_env_report(fake_settings, database=ok_database())
    models = report.checks[3]
    assert models.status == "ok"
    assert models.data["checked"] is False
    assert "跳过" in models.summary


def test_runs_dir_missing_unwritable_and_low_disk(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    # 缺失 → warn
    runs_dir = settings.runs_dir
    for child in runs_dir.iterdir():
        child.unlink()
    runs_dir.rmdir()
    report = collect_env_report(settings, database=ok_database())
    runs = report.checks[4]
    assert runs.status == "warn"
    assert "尚未创建" in runs.summary
    assert runs.data["exists"] is False

    # 存在但不可写 → fail
    runs_dir.mkdir()
    monkeypatch.setattr(
        env_check, "_probe_writable", lambda directory: (False, "PermissionError: denied")
    )
    report = collect_env_report(settings, database=ok_database())
    runs = report.checks[4]
    assert runs.status == "fail"
    assert "不可写" in runs.summary
    assert "PermissionError" in runs.detail
    assert runs.data["writable"] is False

    # 可写但磁盘余量低 → warn
    install_ready_probes(monkeypatch, free_gib=0.5, total_gib=100.0)
    report = collect_env_report(settings, database=ok_database())
    runs = report.checks[4]
    assert runs.status == "warn"
    assert "剩余空间偏低" in runs.summary
    assert runs.data["free_gib"] == 0.5
    assert runs.data["warn_threshold_gib"] == 2.0
    assert "清理" in runs.advice


def test_model_present_tag_boundaries():
    assert _model_present("qwen2.5", ["qwen2.5"]) is True
    assert _model_present("qwen2.5", ["qwen2.5:latest"]) is True
    assert _model_present("qwen2.5", ["qwen2.5:3b"]) is False
    assert _model_present("qwen2.5:latest", ["qwen2.5"]) is True
    assert _model_present("qwen2.5:latest", ["qwen2.5:3b"]) is False
    assert _model_present("qwen2.5:3b", ["qwen2.5:3b"]) is True
    assert _model_present("qwen2.5:3b", ["qwen2.5:latest"]) is False
    assert _model_present("", ["qwen2.5"]) is False


def test_models_error_detail_and_host_redaction(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path, ollama_host="http://user:P@ssw0rd@127.0.0.1:11434")
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    def boom(host, timeout):
        raise RuntimeError(f"ConnectError: failed to reach {host}")

    monkeypatch.setattr(env_check, "_fetch_ollama_models", boom)
    report = collect_env_report(settings, database=ok_database())
    models = report.checks[3]
    assert models.status == "fail"
    assert "ssw0rd" not in models.detail
    assert "://***@" in models.detail
    assert "ssw0rd" not in models.summary
    assert report.config.ollama_host == "http://***@127.0.0.1:11434"
    dumped = json.dumps(report.model_dump(), ensure_ascii=False)
    assert "ssw0rd" not in dumped


def test_runs_dir_file_conflict_is_fail(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    settings.runs_dir.rmdir()
    settings.runs_dir.write_text("not a directory", encoding="utf-8")

    item = _check_runs_dir(settings)
    assert item.status == "fail"
    assert "非目录文件" in item.summary
    assert item.data["is_file"] is True
    assert item.data["writable"] is False


def test_config_summary_forbids_extra_fields():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        EnvConfigSummary(db_url="mysql+pymysql://root:secret@127.0.0.1/db")  # type: ignore[call-arg]


def test_redact_url_credentials_handles_at_in_password(monkeypatch, tmp_path: Path, capsys):
    dsn = "mysql+pymysql://root:P@ssw0rd@127.0.0.1:3306/afsim_bs_db?charset=utf8mb4"
    redacted = redact_url_credentials(dsn)
    assert redacted == "mysql+pymysql://***@127.0.0.1:3306/afsim_bs_db?charset=utf8mb4"
    assert "ssw0rd" not in redacted
    assert "P@" not in redacted

    pytest.importorskip("sqlalchemy", reason="未安装 sqlalchemy（可选组 web）")
    from afsim_lg.db import engine as engine_mod

    assert engine_mod.redact_dsn_text(dsn) == redacted
    assert "ssw0rd" not in engine_mod.redact_dsn_text(f"OperationalError for {dsn}")

    # CLI doctor 异常兜底分支同样必须脱敏
    from afsim_lg import cli

    settings = make_settings(tmp_path, db_url=dsn)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch, free_gib=0.5)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(
        engine_mod,
        "diagnose_database",
        lambda url, schema_error="": (_ for _ in ()).throw(RuntimeError(f"boom {url}")),
    )
    code = cli.main(["doctor", "--json"])
    assert code == 1
    # main() 输出到 stdout，由 capsys 捕获
    out = capsys.readouterr().out
    payload = json.loads(out)
    db_item = next(item for item in payload["checks"] if item["key"] == "database")
    assert db_item["status"] == "fail"
    assert "ssw0rd" not in out
    assert "://***@" in db_item["detail"]


def test_assets_missing_corpus_and_compiled(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    # 缺少关键装备语料 → fail
    specs = settings.project_root / "equip_data" / "equipment_specs.jsonl"
    specs.unlink()
    report = collect_env_report(settings, database=ok_database())
    assets = report.checks[5]
    assert assets.status == "fail"
    assert "装备语料" in assets.summary
    assert assets.data["ready"] == 3 and assets.data["total"] == 4

    specs.write_text("{}\n", encoding="utf-8")
    # 缺少编译表与知识语料目录 → warn
    (settings.project_root / "data" / "catalog" / "platforms.compiled.json").unlink()
    settings.corpus_root.rmdir()
    report = collect_env_report(settings, database=ok_database())
    assets = report.checks[5]
    assert assets.status == "warn"
    assert "部分资产与语料缺失" in assets.summary
    assert assets.data["ready"] == 2
    assert any("platforms.compiled.json" in name for name in assets.data["missing"])

    # 配置了不存在的参考资料目录 → warn
    ref_settings = make_settings(tmp_path, references_root=tmp_path / "no-refs")
    prepare_ready_env(ref_settings)
    report = collect_env_report(ref_settings, database=ok_database())
    assets = report.checks[5]
    assert assets.status == "warn"
    assert any("references" in name for name in assets.data["missing"])


def test_database_optional_warn_fail_and_none(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    # 未接入检查 → warn
    report = collect_env_report(settings)
    database = report.checks[6]
    assert database.status == "warn"
    assert report.status == "warn"

    # 未配置数据库（入口层给的 warn）→ warn，不改变其它项
    not_configured = {
        "key": "database",
        "label": "数据库",
        "status": "warn",
        "summary": "未配置数据库（可选）",
        "detail": "…",
        "advice": "需要历史/文档时配置",
        "data": {"configured": False},
    }
    report = collect_env_report(settings, database=not_configured)
    assert report.status == "warn"
    assert report.checks[6].summary == "未配置数据库（可选）"

    # 数据库初始化/连接失败 → fail 且保留原因与建议
    failed = {
        "key": "database",
        "label": "数据库",
        "status": "fail",
        "summary": "数据库连接失败",
        "detail": "OperationalError: Can't connect to MySQL",
        "advice": "确认 MySQL 已启动",
        "data": {"configured": True, "reachable": False},
    }
    report = collect_env_report(settings, database=failed)
    assert report.status == "fail"
    assert report.checks[6].status == "fail"
    assert "Can't connect" in report.checks[6].detail
    assert "MySQL" in report.checks[6].advice


def test_config_summary_redacts_secrets(monkeypatch, tmp_path: Path):
    settings = make_settings(
        tmp_path,
        db_url="mysql+pymysql://root:topsecretpw@127.0.0.1:3306/afsim_bs_db?charset=utf8mb4",
        cesium_token="CESIUM-SECRET-TOKEN-123",
    )
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    monkeypatch.setenv("AFSIM_CESIUM_TOKEN", "ENV-SECRET-TOKEN-456")

    report = collect_env_report(settings, database=ok_database())
    dumped = json.dumps(report.model_dump(), ensure_ascii=False)

    assert "topsecretpw" not in dumped
    assert "CESIUM-SECRET-TOKEN-123" not in dumped
    assert "ENV-SECRET-TOKEN-456" not in dumped
    assert "mysql+pymysql://" not in dumped
    assert "db_url" not in report.config.model_dump()
    assert "cesium_token" not in report.config.model_dump()
    assert report.config.db_configured is True
    assert report.config.cesium_token_configured is True
    # 非敏感项仍然展示
    assert report.config.db_host == "127.0.0.1"
    assert report.config.llm_model == "qwen2.5-coder-7b"
    assert report.config.project_root == str(settings.project_root)


def test_format_env_report_contains_table_and_advice(monkeypatch, tmp_path: Path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch, free_gib=0.5)
    report = collect_env_report(settings, database=ok_database())
    assert report.status == "warn"

    text = format_env_report(report)
    assert text.startswith("环境诊断：提醒（WARN）")
    assert "[WARN]" in text
    assert "[OK  ]" in text
    assert "运行目录：" in text
    assert "建议：" in text
    assert "配置摘要（已脱敏" in text
    assert "db_configured: 未配置" in text
    assert "cesium_token_configured: 未配置" in text
    assert "topsecret" not in text and "SECRET" not in text

    fail_report = collect_env_report(
        settings, database={**ok_database(), "status": "fail", "summary": "数据库连接失败"}
    )
    fail_text = format_env_report(fail_report)
    assert "[FAIL]" in fail_text
    assert "环境诊断：失败（FAIL）" in fail_text


# --------------------------------------------------------------------------- #
# 数据库入口层辅助（db.engine.diagnose_database）
# --------------------------------------------------------------------------- #
def test_diagnose_database_warn_ok_fail_and_redaction(monkeypatch, tmp_path: Path):
    pytest.importorskip("sqlalchemy", reason="未安装 sqlalchemy（可选组 web）")
    from afsim_lg.db import engine as engine_mod

    # 未配置 → warn
    item = engine_mod.diagnose_database("")
    assert item["status"] == "warn"
    assert item["data"]["configured"] is False

    # 连接失败：返回的 detail 中的 DSN 凭据段必须被脱敏
    dsn = "mysql+pymysql://root:topsecretpw@127.0.0.1:3306/afsim_bs_db"
    with monkeypatch.context() as patch:
        patch.setattr(
            engine_mod,
            "probe",
            lambda target: (False, f"OperationalError for {target}"),
        )
        item = engine_mod.diagnose_database(dsn)
    assert item["status"] == "fail"
    assert "topsecretpw" not in json.dumps(item, ensure_ascii=False)
    assert "://***@" in item["detail"]
    assert "MySQL" in item["advice"]

    # 启动期初始化失败缓存 → fail 且带原因
    schema_failed = engine_mod.diagnose_database(dsn, schema_error="数据库初始化失败：Access denied for user root")
    assert schema_failed["status"] == "fail"
    assert "初始化失败" in schema_failed["summary"]
    assert "Access denied" in schema_failed["detail"]

    # 原样透传成功探针
    with monkeypatch.context() as patch:
        patch.setattr(engine_mod, "probe", lambda target: (True, "connected"))
        item = engine_mod.diagnose_database(dsn)
    assert item["status"] == "ok"
    assert item["summary"] == "已连接"

    # 真实 SQLite 失败场景（目录路径当数据库文件 → 无法打开）
    real_fail = engine_mod.diagnose_database(f"sqlite:///{tmp_path.as_posix()}")
    assert real_fail["status"] == "fail"
    assert real_fail["detail"]
    engine_mod.dispose_all()


# --------------------------------------------------------------------------- #
# CLI `doctor`
# --------------------------------------------------------------------------- #
def test_cli_doctor_json_and_human_output(monkeypatch, tmp_path: Path, capsys):
    from afsim_lg import cli

    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(
        env_check,
        "_fetch_ollama_models",
        lambda host, timeout: ["qwen2.5-coder-7b:latest"],
    )

    import afsim_lg.db.engine as engine_mod

    monkeypatch.setattr(
        engine_mod,
        "diagnose_database",
        lambda url, schema_error="": {
            "key": "database",
            "label": "数据库",
            "status": "warn",
            "summary": "未配置数据库（可选能力）",
            "detail": "",
            "advice": "按需配置",
            "data": {"configured": False},
        },
    )

    code = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["status"] == "warn"
    assert [item["key"] for item in payload["checks"]] == [
        "python",
        "frontend",
        "afsim",
        "models",
        "runs_dir",
        "assets",
        "database",
    ]
    assert payload["config"]["runs_dir"] == str(settings.runs_dir)

    code = cli.main(["doctor"])
    text = capsys.readouterr().out
    assert code == 0
    assert "环境诊断：提醒（WARN）" in text
    assert "[OK  ] Python 解释器" in text
    assert "配置摘要（已脱敏" in text

    # fail 项 → 退出码 1
    monkeypatch.setattr(
        env_check,
        "_fetch_ollama_models",
        lambda host, timeout: (_ for _ in ()).throw(RuntimeError("ConnectError")),
    )
    code = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["status"] == "fail"

    # --ollama-timeout 非正值：明确报错并返回非 0
    for bad in ("0", "-1"):
        code = cli.main(["doctor", "--ollama-timeout", bad])
        captured = capsys.readouterr()
        assert code != 0
        assert captured.out == ""
        assert "--ollama-timeout 必须大于 0" in captured.err


def test_cli_doctor_handles_missing_db_dependency(monkeypatch, tmp_path: Path, capsys):
    from afsim_lg import cli

    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "afsim_lg.db.engine":
            raise ImportError("no sqlalchemy")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    code = cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    db_item = next(item for item in payload["checks"] if item["key"] == "database")
    assert db_item["status"] == "warn"
    assert "未安装数据库依赖" in db_item["summary"]


# --------------------------------------------------------------------------- #
# Web API `GET /api/config/diagnostics`
# --------------------------------------------------------------------------- #
def test_web_diagnostics_endpoint_without_database(monkeypatch, tmp_path: Path):
    pytest.importorskip("fastapi", reason="未安装 web 依赖（可选组 web）")
    pytest.importorskip("sqlalchemy", reason="未安装 sqlalchemy（可选组 web）")
    from fastapi.testclient import TestClient

    from afsim_lg.db import dispose_all
    from afsim_lg.db import engine as engine_mod
    from afsim_lg.web import app as app_mod
    from afsim_lg.web.app import create_app
    from afsim_lg.web.routers import config as config_router

    settings = make_settings(
        tmp_path,
        db_url="mysql+pymysql://root:dbsecretpw@127.0.0.1:3306/afsim_bs_db",
        cesium_token="WEB-CESIUM-SECRET",
    )
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    monkeypatch.delenv("AFSIM_DB_URL", raising=False)
    monkeypatch.delenv("AFSIM_CESIUM_TOKEN", raising=False)
    monkeypatch.setattr(config_router, "get_settings", lambda: settings)

    # 无数据库（显式 db_url=""）仍返回 200；运行时 runs_dir 与 db_configured 必须与 app.state 一致
    runtime_runs = tmp_path / "runtime-runs"
    runtime_runs.mkdir(parents=True, exist_ok=True)
    app = create_app(db_url="", runs_dir=runtime_runs, templates_path=tmp_path / "templates.json")
    with TestClient(app) as client:
        response = client.get("/api/config/diagnostics")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] in {"ok", "warn", "fail"}
        keys = [item["key"] for item in payload["checks"]]
        assert keys == ["python", "frontend", "afsim", "models", "runs_dir", "assets", "database"]
        db_item = payload["checks"][-1]
        assert db_item["status"] == "warn"
        assert db_item["data"]["configured"] is False
        # 运行态 runs_dir 与数据库配置摘要保持一致（不能回落到配置文件的 db_url / 默认 runs_dir）
        assert payload["config"]["runs_dir"] == str(runtime_runs)
        assert payload["checks"][4]["data"]["path"] == str(runtime_runs)
        assert payload["config"]["db_configured"] is False
        # 脱敏：不出现密码 / token / db_url 键
        dumped = json.dumps(payload, ensure_ascii=False)
        assert "dbsecretpw" not in dumped
        assert "WEB-CESIUM-SECRET" not in dumped
        assert "db_url" not in payload["config"]
        assert "cesium_token" not in payload["config"]
        assert payload["config"]["cesium_token_configured"] is True
        # 既有 /api/health 字段保持向后兼容
        health = client.get("/api/health").json()
        assert set(health) >= {"status", "checks", "version"}
        assert set(health["checks"]) >= {"database", "mission", "ollama"}
    dispose_all()

    # 启动期初始化失败：诊断接口仍 200，数据库单项 fail 且带原因
    original_init = app_mod.init_schema

    def boom(url, *args, **kwargs):
        raise RuntimeError("Access denied for user root")

    monkeypatch.setattr(app_mod, "init_schema", boom)
    monkeypatch.setattr(engine_mod, "init_schema", boom)
    app = create_app(
        db_url=f"sqlite:///{(tmp_path / 'f7.db').as_posix()}",
        runs_dir=settings.runs_dir,
        templates_path=tmp_path / "templates.json",
    )
    with TestClient(app) as client:
        payload = client.get("/api/config/diagnostics").json()
        assert payload["checks"][-1]["status"] == "fail"
        assert "数据库初始化失败" in payload["checks"][-1]["summary"]
        assert "Access denied" in payload["checks"][-1]["detail"]
        assert payload["status"] == "fail"
    monkeypatch.setattr(app_mod, "init_schema", original_init)
    dispose_all()