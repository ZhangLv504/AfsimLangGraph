"""项目配置：AFSIM 路径、模型名、本地存储位置与 B/S 服务配置。

配置集中为不可变的 Settings，环境变量可覆盖默认值，方便在不同机器或测试中切换。
B/S 扩展（`db` / `viz` / `web`）只新增字段与读取函数，不改既有字段语义；凭据
一律走「环境变量 → `code/` 本地私密文件 → 降级」三级优先级，不进源码。
"""

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

# 项目根 = afsim_lg 的上一级，所有默认路径都相对它解析，避免依赖启动目录
PROJECT_ROOT = Path(__file__).resolve().parents[1]
# 本地私密目录（已在 .gitignore 忽略）：Cesium Token、数据库密码
CODE_DIR = PROJECT_ROOT / "code"

DEFAULT_DB_HOST = "127.0.0.1"
DEFAULT_DB_PORT = 3306
DEFAULT_DB_NAME = "afsim_bs_db"
DEFAULT_DB_USER = "root"


@dataclass(frozen=True)
class Settings:
    """一次进程生命周期内使用的配置快照。"""

    project_root: Path
    # 默认使用项目内的 AFSIM 副本，不要求机器上已设置 AFSIM_HOME
    afsim_home: Path
    # bin 与 mission.exe 由 afsim_home 派生，单独开放覆盖是为了兼容自定义安装布局
    afsim_bin: Path
    mission_exe: Path
    ollama_host: str
    llm_model: str
    embed_model: str
    # 集合名固定：建库端与检索端必须同名，换集合名等于换库
    chroma_dir: Path
    corpus_collection: str
    corpus_root: Path
    references_root: Path | None
    rag_dir: Path
    rag_backend: str
    workspace_root: Path
    runs_dir: Path
    model_backend: str
    native_json_schema: bool
    requirement_spec_mode: str
    # --- B/S 扩展（Phase 1）---
    # 前端构建产物目录；存在 index.html 时由 FastAPI 静态托管
    web_dist: Path
    # 生成任务线程池大小：本地 Ollama 与 mission.exe 抢资源，默认串行
    web_max_workers: int
    # 进程内终态任务（done/error）的内存保留上限；超限只淘汰最旧终态任务
    web_max_retained_tasks: int
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    # 完整 DSN；空串表示未配置数据库（不阻塞 CLI / GUI / 离线单测）
    db_url: str = field(default="", repr=False)
    cesium_token: str = field(default="", repr=False)
    behavior_llm_model: str = ""
    # 单次运行模型调用总时间预算（秒）；None 表示不设上限，沿用各调用自身超时
    model_budget_sec: float | None = None


def _project_path(env_name: str, default: Path) -> Path:
    """环境变量优先；相对路径统一按项目根解析，不依赖启动目录。"""
    value = os.getenv(env_name)
    path = Path(value) if value else default
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _int_env(env_name: str, default: int) -> int:
    """整数环境变量；非法值按默认处理，避免一个笔误让服务起不来。"""
    value = os.getenv(env_name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _positive_float_env(env_name: str) -> float | None:
    """正浮点环境变量；未设置、非法或非正值返回 None（不启用对应限制）。"""
    value = (os.getenv(env_name) or "").strip()
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if number > 0 else None


@lru_cache(maxsize=1)
def _local_config(name: str) -> dict:
    """读取 `code/<name>` 私密配置；缺失或损坏按空字典处理。"""
    path = CODE_DIR / name
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _secret_text(name: str) -> str:
    """读取单行凭据文件并 strip；缺失返回空串。"""
    path = CODE_DIR / name
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def cesium_token(settings: Settings | None = None) -> str:
    """Cesium Ion Token：环境变量优先，其次 `code/cesium-token.txt`。

    Returns:
        Token 文本；未配置时为空串，前端据此关闭在线影像/地形依赖。
    """
    env_value = os.getenv("AFSIM_CESIUM_TOKEN", "").strip()
    if env_value:
        return env_value
    if settings is not None and settings.cesium_token:
        return settings.cesium_token
    return _secret_text("cesium-token.txt")


def db_url(settings: Settings | None = None) -> str:
    """数据库 DSN：环境变量 → `code/db-config.json` → 分项拼装。

    优先级（高 → 低）：
    1. `AFSIM_DB_URL` 完整 DSN；
    2. `code/db-config.json` 的 `url`；
    3. `AFSIM_DB_HOST/PORT/NAME/USER/PASSWORD` 与 `code/db-config.json` 同名项拼装。

    密码为空时视为「未配置」，返回空串，让调用方降级而不是拿空密码去撞 MySQL。

    Returns:
        SQLAlchemy DSN；未配置时为空串。
    """
    from urllib.parse import quote

    current = settings or get_settings()
    if current.db_url:
        return current.db_url
    local = _local_config("db-config.json")
    explicit = (os.getenv("AFSIM_DB_URL") or local.get("url") or "").strip()
    if explicit:
        return explicit
    password = os.getenv("AFSIM_DB_PASSWORD") or str(local.get("password") or "")
    if not password:
        return ""
    host = os.getenv("AFSIM_DB_HOST") or str(local.get("host") or current.db_host)
    port = _int_env("AFSIM_DB_PORT", int(local.get("port") or current.db_port))
    name = os.getenv("AFSIM_DB_NAME") or str(local.get("name") or current.db_name)
    user = os.getenv("AFSIM_DB_USER") or str(local.get("user") or current.db_user)
    return (
        f"mysql+pymysql://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{name}?charset=utf8mb4"
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """读取环境变量并返回配置单例。

    缓存保证所有节点拿到同一份配置，避免运行过程中路径或模型名漂移。

    Returns:
        当前进程的配置。
    """
    afsim_home = _project_path("AFSIM_HOME", PROJECT_ROOT / "afsim2.9en")
    afsim_bin = _project_path("AFSIM_BIN", afsim_home / "bin")
    workspace_root = _project_path("AFSIM_WORKSPACE_DIR", PROJECT_ROOT / "workspace")
    references_value = os.getenv("AFSIM_REFERENCES_DIR")
    references_root = (
        _project_path("AFSIM_REFERENCES_DIR", PROJECT_ROOT / "references")
        if references_value
        else None
    )
    return Settings(
        project_root=PROJECT_ROOT,
        afsim_home=afsim_home,
        afsim_bin=afsim_bin,
        mission_exe=afsim_bin / "mission.exe",
        ollama_host=os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"),
        llm_model=(llm_model := os.getenv("AFSIM_LLM_MODEL", "qwen2.5-coder-7b")),
        embed_model=os.getenv("AFSIM_EMBED_MODEL", "bge-m3"),
        behavior_llm_model=os.getenv("AFSIM_BEHAVIOR_LLM_MODEL", "").strip() or llm_model,
        chroma_dir=_project_path("AFSIM_CHROMA_DIR", PROJECT_ROOT / "data" / "chroma"),
        corpus_collection="afsim_corpus",
        corpus_root=_project_path("AFSIM_CORPUS_ROOT", PROJECT_ROOT / "afsim-tools"),
        references_root=references_root,
        rag_dir=_project_path("AFSIM_RAG_DIR", PROJECT_ROOT / "data" / "rag"),
        rag_backend=os.getenv("AFSIM_RAG_BACKEND", "fts"),
        workspace_root=workspace_root,
        runs_dir=_project_path("AFSIM_RUNS_DIR", workspace_root / "runs"),
        model_backend=os.getenv("AFSIM_MODEL", "ollama"),
        # 本机 7B 的原生 Schema 会稳定省略 route；普通 JSON 为默认，设 1 可显式恢复。
        native_json_schema=os.getenv("AFSIM_NATIVE_JSON_SCHEMA", "0").lower()
        not in {"0", "false", "no"},
        requirement_spec_mode=os.getenv("AFSIM_REQUIREMENT_SPEC", "off"),
        web_dist=_project_path("AFSIM_WEB_DIST", PROJECT_ROOT / "web" / "dist"),
        # 本地推理与仿真争抢 CPU/显存，默认单线程串行，必要时用环境变量放开
        web_max_workers=max(1, _int_env("AFSIM_WEB_MAX_WORKERS", 1)),
        # 已结束任务的内存保留上限（默认 200），仅淘汰最旧终态任务，不影响数据库历史
        web_max_retained_tasks=max(1, _int_env("AFSIM_WEB_MAX_RETAINED_TASKS", 200)),
        db_host=os.getenv("AFSIM_DB_HOST", DEFAULT_DB_HOST),
        db_port=_int_env("AFSIM_DB_PORT", DEFAULT_DB_PORT),
        db_name=os.getenv("AFSIM_DB_NAME", DEFAULT_DB_NAME),
        db_user=os.getenv("AFSIM_DB_USER", DEFAULT_DB_USER),
        model_budget_sec=_positive_float_env("AFSIM_MODEL_BUDGET_SEC"),
    )
