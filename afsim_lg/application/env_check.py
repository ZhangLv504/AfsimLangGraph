"""S2-1 单机环境只读诊断：统一检查关键运行项并给出中文状态与排查建议。

本模块属于应用层，不依赖 `web` / `db` / `viz`：数据库状态由入口层（CLI / Web）
探测后通过 `database` 参数注入；模型服务只做一次受超时约束的只读 `GET /api/tags`，
不触发推理。所有检查都不写运行目录（可写性仅以临时探针文件验证后立即删除）。
配置摘要按字段白名单生成，绝不输出数据库密码、`db_url` 凭据段与 Cesium Token。
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from afsim_lg.config import Settings, cesium_token, db_url, get_settings

Status = Literal["ok", "warn", "fail"]
REQUIRED_PYTHON = (3, 12)
LOW_DISK_WARN_GIB = 2.0
DEFAULT_OLLAMA_TIMEOUT_SEC = 1.5

# URL 凭据段脱敏：贪婪匹配到最后一个 `@`，密码本身含 `@`（如 P@ssw0rd）时也不会截断泄露后半段
_URL_CREDENTIALS_RE = re.compile(r"://[^/\s]+@")


def redact_url_credentials(text: str) -> str:
    """把 URL/DSN 文本中的凭据段替换为 `://***@`（纯标准库，可供 db 层复用）。"""
    return _URL_CREDENTIALS_RE.sub("://***@", str(text or ""))


class EnvCheckItem(BaseModel):
    """单项检查结果：状态、摘要、细节与可执行建议。"""

    key: str
    label: str
    status: Status
    summary: str = ""
    detail: str = ""
    advice: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class EnvConfigSummary(BaseModel):
    """脱敏配置摘要：字段白名单，不含任何凭据原文。"""

    model_config = ConfigDict(extra="forbid")

    project_root: str = ""
    python_executable: str = ""
    python_version: str = ""
    afsim_home: str = ""
    afsim_bin: str = ""
    mission_exe: str = ""
    ollama_host: str = ""
    model_backend: str = ""
    llm_model: str = ""
    behavior_llm_model: str = ""
    embed_model: str = ""
    rag_backend: str = ""
    corpus_root: str = ""
    references_root: str | None = None
    rag_dir: str = ""
    chroma_dir: str = ""
    corpus_collection: str = ""
    workspace_root: str = ""
    runs_dir: str = ""
    web_dist: str = ""
    web_max_workers: int = 1
    db_host: str = ""
    db_port: int = 3306
    db_name: str = ""
    db_user: str = ""
    db_configured: bool = False
    cesium_token_configured: bool = False


class EnvCheckReport(BaseModel):
    """一次环境诊断的完整结果。"""

    generated_at: str
    status: Status
    summary: str
    version: str = ""
    checks: list[EnvCheckItem] = Field(default_factory=list)
    config: EnvConfigSummary


# --------------------------------------------------------------------------- #
# 可注入事实（测试通过 monkeypatch 这些函数覆盖各分支）
# --------------------------------------------------------------------------- #
def _python_facts() -> dict[str, Any]:
    """当前 Python 解释器与虚拟环境事实。"""
    executable = sys.executable
    prefix = sys.prefix
    in_venv = sys.prefix != sys.base_prefix
    return {
        "version": tuple(sys.version_info[:3]),
        "executable": executable,
        "prefix": prefix,
        "in_venv": in_venv,
    }


def _fetch_ollama_models(host: str, timeout: float) -> list[str]:
    """只读查询 Ollama `/api/tags`，返回模型名称列表；失败抛异常由调用方转状态。"""
    response = httpx.get(f"{host.rstrip('/')}/api/tags", timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    models = payload.get("models") if isinstance(payload, dict) else None
    names: list[str] = []
    for entry in models or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name") or entry.get("model")
        if isinstance(name, str) and name:
            names.append(name)
    return names


def _disk_usage(path: Path) -> Any:
    """磁盘用量探测（返回带 total/free 字节数的对象）。"""
    return shutil.disk_usage(path)


def _probe_writable(directory: Path) -> tuple[bool, str]:
    """在目录内写入并立即删除临时探针文件，返回 (是否可写, 错误说明)。"""
    probe = directory / f".env-check-{os.getpid()}-{uuid.uuid4().hex}.tmp"
    try:
        probe.write_text("ok", encoding="utf-8")
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if probe.exists():
                probe.unlink()
        except OSError:
            pass
    return True, ""


def _model_present(configured: str, available: list[str]) -> bool:
    """配置模型名是否在 Ollama 模型列表中。

    无冒号模型名只匹配原名或同名 `:latest`（避免 `qwen2.5` 误命中 `qwen2.5:3b`）；
    带 `:latest` 兼容无标签写法；其余带标签名必须精确匹配。
    """
    target = (configured or "").strip()
    if not target:
        return False
    if target in available:
        return True
    if target.endswith(":latest"):
        bare = target[: -len(":latest")]
        return bool(bare) and bare in available
    if ":" not in target:
        return f"{target}:latest" in available
    return False


# --------------------------------------------------------------------------- #
# 各检查项
# --------------------------------------------------------------------------- #
def _check_python(facts: dict[str, Any]) -> EnvCheckItem:
    version = tuple(facts.get("version") or (0, 0, 0))
    version_text = ".".join(str(part) for part in version[:3])
    required = f"{REQUIRED_PYTHON[0]}.{REQUIRED_PYTHON[1]}"
    in_venv = bool(facts.get("in_venv"))
    executable = str(facts.get("executable") or "")
    prefix = str(facts.get("prefix") or "")
    detail = f"解释器：{executable}；虚拟环境：{prefix if in_venv else '无（系统解释器）'}"
    if version < REQUIRED_PYTHON:
        return EnvCheckItem(
            key="python",
            label="Python 解释器",
            status="fail",
            summary=f"Python {version_text} 低于要求（需要 ≥ {required}）",
            detail=detail,
            advice=(
                "改用项目虚拟环境 .venv\\Scripts\\python.exe（Python 3.12+）启动；"
                "如虚拟环境损坏请重建并安装依赖（pip install -e .）"
            ),
            data={
                "version": version_text,
                "executable": executable,
                "in_venv": in_venv,
                "prefix": prefix if in_venv else "",
            },
        )
    if not in_venv:
        return EnvCheckItem(
            key="python",
            label="Python 解释器",
            status="warn",
            summary=f"Python {version_text}（未在虚拟环境中运行）",
            detail=detail,
            advice=(
                "建议使用项目虚拟环境 .venv\\Scripts\\python.exe 启动，"
                "避免缺少可选依赖（fastapi/sqlalchemy 等）或依赖版本漂移"
            ),
            data={
                "version": version_text,
                "executable": executable,
                "in_venv": in_venv,
                "prefix": "",
            },
        )
    return EnvCheckItem(
        key="python",
        label="Python 解释器",
        status="ok",
        summary=f"Python {version_text}（虚拟环境）",
        detail=detail,
        data={
            "version": version_text,
            "executable": executable,
            "in_venv": in_venv,
            "prefix": prefix,
        },
    )


def _check_frontend(settings: Settings) -> EnvCheckItem:
    index_file = settings.web_dist / "index.html"
    if index_file.is_file():
        return EnvCheckItem(
            key="frontend",
            label="前端构建产物",
            status="ok",
            summary="web/dist/index.html 就绪",
            detail=str(index_file),
            data={"dist_dir": str(settings.web_dist), "index_file": str(index_file)},
        )
    exists = settings.web_dist.is_dir()
    return EnvCheckItem(
        key="frontend",
        label="前端构建产物",
        status="warn",
        summary=(
            "web/dist 缺少 index.html"
            if exists
            else "前端构建产物尚未生成（web/dist/index.html 不存在）"
        ),
        detail=str(index_file),
        advice=(
            "单进程 B/S 部署需要前端产物：在 web/ 目录执行 npm.cmd install（首次）"
            " 后 npm.cmd run build；前后端分离开发模式（npm run dev）不受影响"
        ),
        data={
            "dist_dir": str(settings.web_dist),
            "index_file": str(index_file),
            "exists": exists,
        },
    )


def _check_afsim(settings: Settings) -> EnvCheckItem:
    exe = settings.mission_exe
    exists = exe.is_file()
    executable = bool(exists and os.access(exe, os.X_OK))
    if not exists:
        return EnvCheckItem(
            key="afsim",
            label="AFSIM 外部程序",
            status="fail",
            summary="mission.exe 未找到",
            detail=str(exe),
            advice=(
                "确认 afsim2.9en/bin/mission.exe 存在，或设置 AFSIM_HOME / AFSIM_BIN "
                "指向 AFSIM 2.9 安装目录"
            ),
            data={"path": str(exe), "exists": exists, "executable": executable},
        )
    if not executable:
        return EnvCheckItem(
            key="afsim",
            label="AFSIM 外部程序",
            status="fail",
            summary="mission.exe 存在但不可执行",
            detail=str(exe),
            advice=(
                "检查文件执行权限与安全软件拦截，确认 AFSIM 副本完整；"
                "必要时设置 AFSIM_BIN 指向可用的 bin 目录"
            ),
            data={"path": str(exe), "exists": exists, "executable": executable},
        )
    return EnvCheckItem(
        key="afsim",
        label="AFSIM 外部程序",
        status="ok",
        summary="mission.exe 就绪（存在且可执行）",
        detail=str(exe),
        data={"path": str(exe), "exists": exists, "executable": executable},
    )


def _check_models(settings: Settings, timeout: float) -> EnvCheckItem:
    host = settings.ollama_host
    safe_host = redact_url_credentials(host)
    if settings.model_backend != "ollama":
        return EnvCheckItem(
            key="models",
            label="模型服务",
            status="ok",
            summary=f"模型后端为 {settings.model_backend}（离线替身），跳过 Ollama 连通性检测",
            detail="AFSIM_MODEL 非 ollama",
            data={
                "backend": settings.model_backend,
                "host": safe_host,
                "checked": False,
                "llm_model": settings.llm_model,
                "behavior_llm_model": settings.behavior_llm_model,
            },
        )
    try:
        names = _fetch_ollama_models(host, timeout)
    except Exception as exc:  # noqa: BLE001 - 离线是本机常态，转成 fail 而非抛错
        return EnvCheckItem(
            key="models",
            label="模型服务",
            status="fail",
            summary=f"模型服务不可达（{safe_host}）",
            detail=redact_url_credentials(f"{type(exc).__name__}: {exc}"),
            advice=(
                "确认 Ollama 已启动（ollama list / ollama serve），检查 OLLAMA_HOST 配置，"
                "并确认超时时间内服务可响应"
            ),
            data={
                "backend": settings.model_backend,
                "host": safe_host,
                "checked": True,
                "reachable": False,
                "llm_model": settings.llm_model,
                "behavior_llm_model": settings.behavior_llm_model,
            },
        )
    llm = settings.llm_model
    behavior = settings.behavior_llm_model or llm
    llm_ok = _model_present(llm, names)
    behavior_ok = _model_present(behavior, names)
    missing: list[str] = []
    if not llm_ok:
        missing.append(llm)
    if not behavior_ok and behavior not in missing:
        missing.append(behavior)
    if missing:
        # 生成模型与独立配置的行为模型同时缺失时一并列出（同名字不重复）
        behavior_missing = behavior != llm and behavior in missing
        if not llm_ok and behavior_missing:
            summary = f"Ollama 在线，但缺少生成模型 {llm} 与行为模型 {behavior}"
            advice = (
                f"执行 ollama pull {llm} 与 ollama pull {behavior}，"
                "或通过 AFSIM_LLM_MODEL / AFSIM_BEHAVIOR_LLM_MODEL 指定已安装模型"
            )
        elif not llm_ok:
            summary = f"Ollama 在线，但缺少生成模型 {llm}"
            advice = f"执行 ollama pull {llm}，或通过 AFSIM_LLM_MODEL 指定已安装模型"
        else:
            summary = f"Ollama 在线，但缺少行为模型 {behavior}"
            advice = (
                f"执行 ollama pull {behavior}，"
                "或通过 AFSIM_BEHAVIOR_LLM_MODEL 指定已安装模型（仅 tactic 模式需要行为模型）"
            )
        return EnvCheckItem(
            key="models",
            label="模型服务",
            status="fail" if not llm_ok else "warn",
            summary=summary,
            detail=f"服务模型：{', '.join(names) or '（空）'}",
            advice=advice,
            data={
                "backend": settings.model_backend,
                "host": safe_host,
                "checked": True,
                "reachable": True,
                "llm_model": llm,
                "behavior_llm_model": behavior,
                "available": names,
                "missing": missing,
            },
        )
    model_text = llm if behavior == llm else f"{llm} / {behavior}"
    return EnvCheckItem(
        key="models",
        label="模型服务",
        status="ok",
        summary=f"Ollama 在线，模型已就绪（{model_text}）",
        detail=f"{safe_host}；服务模型：{', '.join(names) or '（空）'}",
        data={
            "backend": settings.model_backend,
            "host": safe_host,
            "checked": True,
            "reachable": True,
            "llm_model": llm,
            "behavior_llm_model": behavior,
            "available": names,
            "missing": [],
        },
    )


def _check_runs_dir(settings: Settings) -> EnvCheckItem:
    runs_dir = settings.runs_dir
    if runs_dir.exists() and not runs_dir.is_dir():
        return EnvCheckItem(
            key="runs_dir",
            label="运行目录",
            status="fail",
            summary="运行目录路径被非目录文件占用",
            detail=f"{runs_dir} 是文件而非目录",
            advice=(
                "移除或重命名占用该路径的文件，或通过 AFSIM_RUNS_DIR / AFSIM_WORKSPACE_DIR "
                "指向可写目录"
            ),
            data={
                "path": str(runs_dir),
                "exists": False,
                "is_file": True,
                "writable": False,
            },
        )
    exists = runs_dir.is_dir()
    writable = False
    write_error = ""
    if exists:
        writable, write_error = _probe_writable(runs_dir)
        if not writable:
            return EnvCheckItem(
                key="runs_dir",
                label="运行目录",
                status="fail",
                summary="运行目录存在但不可写",
                detail=f"{runs_dir}：{write_error}",
                advice=(
                    "检查目录权限/磁盘只读状态，关闭占用该目录的程序；"
                    "或通过 AFSIM_RUNS_DIR / AFSIM_WORKSPACE_DIR 指向可写目录"
                ),
                data={
                    "path": str(runs_dir),
                    "exists": True,
                    "writable": False,
                    "error": write_error,
                },
            )

    # 磁盘余量：取运行目录或其最近的已存在祖先
    anchor = runs_dir if exists else runs_dir.parent
    while not anchor.exists() and anchor.parent != anchor:
        anchor = anchor.parent
    free_gib: float | None = None
    total_gib: float | None = None
    disk_low = False
    disk_error = ""
    try:
        usage = _disk_usage(anchor)
        free_gib = round(usage.free / (1024 ** 3), 2)
        total_gib = round(usage.total / (1024 ** 3), 2)
        disk_low = usage.free < LOW_DISK_WARN_GIB * (1024 ** 3)
    except OSError as exc:
        disk_error = f"{type(exc).__name__}: {exc}"

    data: dict[str, Any] = {
        "path": str(runs_dir),
        "exists": exists,
        "writable": writable,
        "free_gib": free_gib,
        "total_gib": total_gib,
        "warn_threshold_gib": LOW_DISK_WARN_GIB,
    }
    if disk_error:
        data["disk_error"] = disk_error

    if disk_low:
        base_summary = (
            "运行目录可写" if exists else "运行目录尚未创建"
        )
        return EnvCheckItem(
            key="runs_dir",
            label="运行目录",
            status="warn",
            summary=(
                f"{base_summary}，但磁盘剩余空间偏低（{free_gib:.2f} GiB，"
                f"低于 {LOW_DISK_WARN_GIB:.0f} GiB）"
            ),
            detail=f"所在磁盘：{anchor}；剩余 {free_gib:.2f} GiB / 总 {total_gib:.2f} GiB；目录：{runs_dir}",
            advice=(
                "清理 workspace/runs 下不再需要的旧运行目录，或通过 AFSIM_WORKSPACE_DIR "
                "/ AFSIM_RUNS_DIR 迁移到空间更大的磁盘"
            ),
            data=data,
        )
    if not exists:
        return EnvCheckItem(
            key="runs_dir",
            label="运行目录",
            status="warn",
            summary="运行目录尚未创建",
            detail=f"{runs_dir} 不存在；磁盘剩余 {free_gib:.2f} GiB" if free_gib is not None else str(runs_dir),
            advice=(
                "首次生成时会自动创建该目录；若启动后仍未创建，请检查 AFSIM_WORKSPACE_DIR "
                "/ AFSIM_RUNS_DIR 是否指向可写位置及其父目录权限"
            ),
            data=data,
        )
    summary = (
        f"运行目录存在且可写，磁盘剩余 {free_gib:.2f} GiB"
        if free_gib is not None
        else "运行目录存在且可写"
    )
    detail = (
        f"{runs_dir}；所在磁盘剩余 {free_gib:.2f} GiB / 总 {total_gib:.2f} GiB（{anchor}）"
        if free_gib is not None and total_gib is not None
        else str(runs_dir)
    )
    if disk_error:
        detail += f"；磁盘余量查询失败：{disk_error}"
    return EnvCheckItem(
        key="runs_dir",
        label="运行目录",
        status="ok",
        summary=summary,
        detail=detail,
        data=data,
    )


def _check_assets(settings: Settings) -> EnvCheckItem:
    project_root = settings.project_root
    entries: list[dict[str, Any]] = [
        {
            "name": "装备语料 equipment_specs.jsonl",
            "path": project_root / "equip_data" / "equipment_specs.jsonl",
            "is_dir": False,
            "severity": "fail",
            "advice": "确认仓库完整（equip_data/ 未随包或损坏时重新拉取/从备份恢复）",
        },
        {
            "name": "平台资产编译表 platforms.compiled.json",
            "path": project_root / "data" / "catalog" / "platforms.compiled.json",
            "is_dir": False,
            "severity": "warn",
            "advice": "重新运行资产库离线编译（equip_data + curated_overlay → data/catalog/ 编译表）",
        },
        {
            "name": "武器资产编译表 weapons.compiled.json",
            "path": project_root / "data" / "catalog" / "weapons.compiled.json",
            "is_dir": False,
            "severity": "warn",
            "advice": "重新运行资产库离线编译，补齐 data/catalog/weapons.compiled.json",
        },
        {
            "name": "知识语料目录 afsim-tools",
            "path": settings.corpus_root,
            "is_dir": True,
            "severity": "warn",
            "advice": "确认 afsim-tools/ 存在或设置 AFSIM_CORPUS_ROOT（仅影响 RAG 索引重建与 L3 行为检索）",
        },
    ]
    if settings.references_root is not None:
        entries.append(
            {
                "name": "参考资料目录 references",
                "path": settings.references_root,
                "is_dir": True,
                "severity": "warn",
                "advice": "检查 AFSIM_REFERENCES_DIR 是否指向存在的参考资料目录，或取消该环境变量",
            }
        )

    results: list[dict[str, Any]] = []
    for entry in entries:
        path = Path(entry["path"])
        exists = path.is_dir() if entry["is_dir"] else path.is_file()
        results.append(
            {
                "name": entry["name"],
                "path": str(path),
                "exists": exists,
                "severity": entry["severity"],
                "advice": entry["advice"],
            }
        )
    missing = [item for item in results if not item["exists"]]
    ready = len(results) - len(missing)
    data = {
        "entries": results,
        "ready": ready,
        "total": len(results),
        "missing": [item["name"] for item in missing],
    }
    if not missing:
        return EnvCheckItem(
            key="assets",
            label="资产与语料目录",
            status="ok",
            summary=f"资产与语料就绪（{ready}/{len(results)}）",
            detail="；".join(f"{item['name']}：{item['path']}" for item in results),
            data=data,
        )
    hard_missing = [item for item in missing if item["severity"] == "fail"]
    missing_names = "、".join(item["name"] for item in missing)
    advice_parts: list[str] = []
    for item in missing:
        if item["advice"] not in advice_parts:
            advice_parts.append(item["advice"])
    status: Status = "fail" if hard_missing else "warn"
    summary = (
        f"缺少关键资产语料：{missing_names}"
        if hard_missing
        else f"部分资产与语料缺失（就绪 {ready}/{len(results)}）：{missing_names}"
    )
    return EnvCheckItem(
        key="assets",
        label="资产与语料目录",
        status=status,
        summary=summary,
        detail="；".join(
            f"{item['name']}：{'就绪' if item['exists'] else '缺失'}（{item['path']}）"
            for item in results
        ),
        advice="；".join(advice_parts),
        data=data,
    )


def _check_database(database: dict[str, Any] | None) -> EnvCheckItem:
    if not database:
        return EnvCheckItem(
            key="database",
            label="数据库",
            status="warn",
            summary="未接入数据库检查（数据库为可选能力）",
            detail="当前入口未探测数据库；未配置数据库时方案历史/文档/三维回放不可用，生成不受影响",
            advice="在 CLI（doctor）或 Web 入口下查看数据库状态；需要时按运行程序方法步骤 §3.1 配置",
            data={"configured": False, "checked": False},
        )
    status = database.get("status", "warn")
    if status not in {"ok", "warn", "fail"}:
        status = "warn"
    return EnvCheckItem(
        key=str(database.get("key") or "database"),
        label=str(database.get("label") or "数据库"),
        status=status,
        summary=str(database.get("summary") or ""),
        detail=str(database.get("detail") or ""),
        advice=str(database.get("advice") or ""),
        data=dict(database.get("data") or {}),
    )


# --------------------------------------------------------------------------- #
# 汇总与格式化
# --------------------------------------------------------------------------- #
def _counts(checks: list[EnvCheckItem]) -> dict[str, int]:
    counts = {"ok": 0, "warn": 0, "fail": 0}
    for item in checks:
        counts[item.status] += 1
    return counts


def _overall_status(checks: list[EnvCheckItem]) -> Status:
    if any(item.status == "fail" for item in checks):
        return "fail"
    if any(item.status == "warn" for item in checks):
        return "warn"
    return "ok"


def _summary_text(status: Status, checks: list[EnvCheckItem]) -> str:
    counts = _counts(checks)
    detail = f"通过 {counts['ok']} / 提醒 {counts['warn']} / 失败 {counts['fail']}（共 {len(checks)} 项）"
    if status == "ok":
        return f"环境诊断通过：{detail}，可以开始使用。"
    if status == "warn":
        return f"环境诊断有提醒：{detail}，大部分功能可用，请按建议处理标黄项。"
    return f"环境诊断未通过：{detail}，请先处理标红项再生成想定。"


def _config_summary(
    settings: Settings,
    facts: dict[str, Any],
    *,
    database: dict[str, Any] | None = None,
) -> EnvConfigSummary:
    """按白名单生成脱敏配置摘要：只输出布尔化的凭据存在性，不输出任何凭据文本。"""
    version = tuple(facts.get("version") or (0, 0, 0))
    db_configured = bool(db_url(settings))
    db_data = database.get("data") if isinstance(database, dict) else None
    if isinstance(db_data, dict) and db_data.get("configured") is False:
        # Web 显式 db_url="" 时不能因本地私密文件回落的 db_url(settings) 显示成已配置，
        # 必须与入口层实际探测结果 checks["database"].data.configured 保持一致。
        db_configured = False
    return EnvConfigSummary(
        project_root=str(settings.project_root),
        python_executable=str(facts.get("executable") or ""),
        python_version=".".join(str(part) for part in version[:3]),
        afsim_home=str(settings.afsim_home),
        afsim_bin=str(settings.afsim_bin),
        mission_exe=str(settings.mission_exe),
        ollama_host=redact_url_credentials(settings.ollama_host),
        model_backend=settings.model_backend,
        llm_model=settings.llm_model,
        behavior_llm_model=settings.behavior_llm_model,
        embed_model=settings.embed_model,
        rag_backend=settings.rag_backend,
        corpus_root=str(settings.corpus_root),
        references_root=str(settings.references_root) if settings.references_root else None,
        rag_dir=str(settings.rag_dir),
        chroma_dir=str(settings.chroma_dir),
        corpus_collection=settings.corpus_collection,
        workspace_root=str(settings.workspace_root),
        runs_dir=str(settings.runs_dir),
        web_dist=str(settings.web_dist),
        web_max_workers=settings.web_max_workers,
        db_host=settings.db_host,
        db_port=settings.db_port,
        db_name=settings.db_name,
        db_user=settings.db_user,
        db_configured=db_configured,
        cesium_token_configured=bool(cesium_token(settings)),
    )


def collect_env_report(
    settings: Settings | None = None,
    *,
    database: dict[str, Any] | None = None,
    ollama_timeout: float = DEFAULT_OLLAMA_TIMEOUT_SEC,
) -> EnvCheckReport:
    """执行全部只读环境检查并返回统一报告。

    Args:
        settings: 可注入配置；None 使用进程配置。
        database: 入口层探测好的数据库检查项（key/label/status/summary/detail/advice/data）；
            None 时记为 warn（未接入检查）。
        ollama_timeout: Ollama 连通性与模型列表查询超时（秒）。

    Returns:
        统一环境诊断报告。
    """
    from afsim_lg import __version__

    current = settings or get_settings()
    facts = _python_facts()
    checks = [
        _check_python(facts),
        _check_frontend(current),
        _check_afsim(current),
        _check_models(current, ollama_timeout),
        _check_runs_dir(current),
        _check_assets(current),
        _check_database(database),
    ]
    status = _overall_status(checks)
    return EnvCheckReport(
        generated_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        status=status,
        summary=_summary_text(status, checks),
        version=__version__,
        checks=checks,
        config=_config_summary(current, facts, database=database),
    )


def append_env_check(report: EnvCheckReport, item: EnvCheckItem) -> EnvCheckReport:
    """在既有环境诊断报告末尾追加一项检查，并按同一口径重算整体状态与摘要。

    入口层需要补充自身检查项（如服务端口占用探测）时复用本函数，避免直接触碰
    模块私有聚合函数。

    Args:
        report: 既有诊断报告（通常来自 `collect_env_report`）。
        item: 要追加的检查项。

    Returns:
        追加后的新报告（不修改原报告）。
    """
    checks = [*report.checks, item]
    status = _overall_status(checks)
    return report.model_copy(
        update={"checks": checks, "status": status, "summary": _summary_text(status, checks)}
    )


def format_env_report(report: EnvCheckReport) -> str:
    """把诊断报告格式化为 CLI 人类可读表格文本。"""
    badges = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
    labels = {"ok": "通过", "warn": "提醒", "fail": "失败"}
    counts = _counts(report.checks)
    lines = [
        f"环境诊断：{labels[report.status]}（{report.status.upper()}）",
        report.summary,
        f"生成时间：{report.generated_at}    版本：{report.version or '—'}",
        "",
    ]
    for item in report.checks:
        lines.append(f"[{badges[item.status]}] {item.label}：{item.summary}")
        if item.detail:
            lines.append(f"       {item.detail}")
        if item.advice:
            lines.append(f"       建议：{item.advice}")
    lines.extend(
        [
            "",
            f"配置摘要（已脱敏，不含数据库密码 / DSN 凭据 / Cesium Token）"
            f"：通过 {counts['ok']} · 提醒 {counts['warn']} · 失败 {counts['fail']}",
        ]
    )
    for name, value in report.config.model_dump().items():
        if isinstance(value, bool):
            text = "已配置" if value else "未配置"
        elif value in (None, ""):
            text = "未设置"
        else:
            text = str(value)
        lines.append(f"  {name}: {text}")
    return "\n".join(lines)