"""项目配置：AFSIM 路径、模型名与本地存储位置。

配置集中为不可变的 Settings，环境变量可覆盖默认值，方便在不同机器或测试中切换。
"""

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

# 项目根 = afsim_lg 的上一级，所有默认路径都相对它解析，避免依赖启动目录
PROJECT_ROOT = Path(__file__).resolve().parents[1]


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
    checks_mode: str
    render_mode: str


def _project_path(env_name: str, default: Path) -> Path:
    """环境变量优先；相对路径统一按项目根解析，不依赖启动目录。"""
    value = os.getenv(env_name)
    path = Path(value) if value else default
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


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
        llm_model=os.getenv("AFSIM_LLM_MODEL", "qwen2.5-coder-7b"),
        embed_model=os.getenv("AFSIM_EMBED_MODEL", "bge-m3"),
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
        checks_mode=os.getenv("AFSIM_CHECKS", "spec"),
        render_mode=os.getenv("AFSIM_RENDER", "ir"),
    )


def render_mode(settings: Settings | None = None) -> str:
    """返回渲染模式；非法值立即失败，避免静默走错链路。"""
    value = (settings or get_settings()).render_mode.lower()
    if value not in {"ir", "legacy"}:
        raise ValueError(f"未知 AFSIM_RENDER：{value}")
    return value
