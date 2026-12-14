"""只读导出器：从已完成的运行目录导出运行摘要 JSON。

只读已有 `manifest.json` 与运行目录内容：不发起模型请求、不重新执行仿真、
不修改源运行目录。导出文件只能写到运行目录之外。

导出的是审阅用摘要，不参与正式生成与交付判定；`manifest.json` 的键集合不因
本模块改变。历史报告按缺省字段读取：没有 `schema_version` 视为 v1，
没有 `format` 时按 `chain` 推导（只有 `blueprint` 落到蓝图格式）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from afsim_lg import SCHEMA_VERSION
from afsim_lg.application.formats import format_from_chain

EXPORT_VERSION = 1
MANIFEST_FILE = "manifest.json"
MODEL_CALLS_FILE = "model_calls.json"

# 与 contract.manifest_schema_version 同口径：缺省按 v1，只接受 1 与当前版本
_SUPPORTED_SCHEMA_VERSIONS = frozenset({1, SCHEMA_VERSION})

# v2 报告字段与仍在读取的历史字段；其余键一律进 unknown_fields
_KNOWN_MANIFEST_KEYS = frozenset(
    {
        "schema_version",
        "run_id",
        "requirement",
        "chain",
        "mode",
        "format",
        "fallback_to_laydown",
        "deliverable",
        "behavior_layer",
        "degradations",
        "error_code",
        "status",
        "fail",
        "fail_reason",
        "default_fallbacks",
        "parse_error",
        "laydown",
        "laydown_summary",
        "decisions",
        "behavior",
        "behavior_residual",
        "contract",
        "mission",
        "checks",
        "warnings",
        "issues",
        "evidence",
        "repairs",
        "attempts",
        "capabilities",
        "run_dir",
        "components",
        "customer",
        "purity",
        # AFSIM_REQUIREMENT_SPEC=shadow 时由 build_manifest 的 spec_fields 写入
        "requirement_spec_summary",
    }
)


class ExportError(RuntimeError):
    """运行目录里没有可用的报告，调用方不得把导出结果当作交付结论。"""


def _json_safe(value: Any) -> Any:
    """转成可序列化的 JSON 值；非有限数与未知类型降级，不抛错。"""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return str(value)


def _text(manifest: dict, key: str) -> str:
    value = manifest.get(key)
    return value if isinstance(value, str) else ""


def _optional_text(manifest: dict, key: str) -> str | None:
    value = manifest.get(key)
    return value if isinstance(value, str) and value else None


def _count(manifest: dict, key: str) -> int:
    value = manifest.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _schema_version(manifest: dict) -> int | None:
    """报告版本：缺省或 None 按 v1；显式已知版本保留；非法取值归为 None。

    与 `contract.manifest_schema_version` 的口径一致，但只读导出器不抛错：
    bool、字符串、0、未知版本号都记为 None，供审阅者识别坏报告。
    """
    if "schema_version" not in manifest or manifest["schema_version"] is None:
        return 1
    value = manifest["schema_version"]
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value in _SUPPORTED_SCHEMA_VERSIONS else None


def _list_field(manifest: dict, key: str) -> list:
    """只接受原始列表；坏报告里的字符串或数字兜底为空列表，不透出非列表类型。"""
    value = manifest.get(key)
    return _json_safe(value) if isinstance(value, list) else []


def _checks_summary(manifest: dict) -> dict:
    checks = manifest.get("checks")
    items = checks if isinstance(checks, list) else []
    failed_items: list[dict] = []
    warnings = 0
    passed = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        ok = bool(item.get("ok"))
        severity = item.get("severity")
        if ok:
            passed += 1
        else:
            failed_items.append(
                {
                    "name": _text(item, "name"),
                    "code": _text(item, "code"),
                    "severity": severity if isinstance(severity, str) else "",
                    "detail": _text(item, "detail"),
                }
            )
        if severity == "warning":
            warnings += 1
    return {
        "total": len([item for item in items if isinstance(item, dict)]),
        "passed": passed,
        "failed": len(failed_items),
        "warnings": warnings,
        "failed_items": failed_items,
    }


def _issues_summary(manifest: dict) -> list[dict]:
    issues = manifest.get("issues")
    if not isinstance(issues, list):
        return []
    return [
        {
            "code": _text(item, "code"),
            "path": _text(item, "path"),
            "severity": item.get("severity") if isinstance(item.get("severity"), str) else "",
        }
        for item in issues
        if isinstance(item, dict)
    ]


def _capabilities_summary(manifest: dict) -> dict:
    capabilities = manifest.get("capabilities")
    data = capabilities if isinstance(capabilities, dict) else {}
    blocking = data.get("blocking")
    blocking = blocking if isinstance(blocking, dict) else {}

    def _count(value: Any) -> int:
        # 现行 manifest 存整数计数，历史报告存明细列表；只认列表会一律导出 0
        # （2026-12-15 复核 P2-02，S1-CON-01 同样可复现）。
        if isinstance(value, bool):
            return 0
        if isinstance(value, int):
            return max(value, 0)
        return len(value) if isinstance(value, list) else 0

    return {
        "unsupported": _count(data.get("unsupported")),
        "approximated": _count(data.get("approximated")),
        "blocking_hard": _count(blocking.get("hard")),
        "blocking_soft": _count(blocking.get("soft")),
    }


def _artifact_listing(run_dir: Path) -> list[dict]:
    listing: list[dict] = []
    for path in sorted(run_dir.rglob("*")):
        if not path.is_file():
            continue
        listing.append(
            {
                "name": path.relative_to(run_dir).as_posix(),
                "size": path.stat().st_size,
            }
        )
    return listing


def _model_calls(run_dir: Path) -> dict | None:
    path = run_dir / MODEL_CALLS_FILE
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    calls = payload.get("calls")
    if not isinstance(calls, list):
        return {"count": 0, "failed": 0, "elapsed_sec": 0.0}

    failed = 0
    elapsed = 0.0
    for item in calls:
        if not isinstance(item, dict):
            continue
        if item.get("ok") is False:
            failed += 1
        value = item.get("elapsed_sec", 0)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            value = 0
        elif not math.isfinite(float(value)):
            value = 0
        elapsed += float(value)
    return {
        "count": len(calls),
        "failed": failed,
        "elapsed_sec": round(elapsed, 4),
    }


def _unknown_fields(manifest: dict) -> list[dict]:
    unknown = [
        {"key": key, "type": type(value).__name__}
        for key, value in manifest.items()
        if key not in _KNOWN_MANIFEST_KEYS
    ]
    return sorted(unknown, key=lambda item: item["key"])


def build_run_summary(run_dir: Path | str) -> dict:
    """读取运行目录并构造运行摘要；不写任何文件。

    Raises:
        ExportError: 运行目录不存在、没有 `manifest.json`，或报告不是 JSON 对象。
    """
    root = Path(run_dir)
    if not root.is_dir():
        raise ExportError(f"运行目录不存在：{root}")
    manifest_path = root / MANIFEST_FILE
    if not manifest_path.is_file():
        raise ExportError(f"运行目录缺少 {MANIFEST_FILE}：{root}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExportError(f"{MANIFEST_FILE} 无法解析：{root}") from exc
    if not isinstance(manifest, dict):
        raise ExportError(f"{MANIFEST_FILE} 不是 JSON 对象：{root}")

    schema_version = _schema_version(manifest)

    declared_format = _optional_text(manifest, "format")
    output_format = declared_format or format_from_chain(manifest.get("chain"))

    deliverable = manifest.get("deliverable")
    if not isinstance(deliverable, bool):
        deliverable = None

    return {
        "export_version": EXPORT_VERSION,
        "run_id": _optional_text(manifest, "run_id") or root.name,
        "run_dir": str(root),
        "schema_version": schema_version,
        "requirement": _text(manifest, "requirement"),
        "chain": _optional_text(manifest, "chain"),
        "mode": _optional_text(manifest, "mode"),
        "format": output_format,
        "status": _optional_text(manifest, "status"),
        "deliverable": deliverable,
        "error_code": _optional_text(manifest, "error_code"),
        "fail_reason": _text(manifest, "fail_reason"),
        "parse_error": _text(manifest, "parse_error"),
        "attempts": _count(manifest, "attempts"),
        "behavior_layer": _optional_text(manifest, "behavior_layer"),
        "degradations": _list_field(manifest, "degradations"),
        "default_fallbacks": _list_field(manifest, "default_fallbacks"),
        "checks": _checks_summary(manifest),
        "issues": _issues_summary(manifest),
        "capabilities": _capabilities_summary(manifest),
        "artifacts": _artifact_listing(root),
        "model_calls": _model_calls(root),
        "unknown_fields": _unknown_fields(manifest),
    }


def export_run_summary(
    run_dir: Path | str, out_path: Path | str | None = None
) -> dict:
    """构造运行摘要；给了 `out_path` 时额外写出独立 JSON 文件。

    Raises:
        ExportError: 运行目录没有可用报告。
        ValueError: 导出文件位于源运行目录内，或路径不可用。
    """
    summary = build_run_summary(run_dir)
    if out_path is None:
        return summary

    root = Path(run_dir).resolve()
    target = Path(out_path)
    if not target.is_absolute():
        raise ValueError("导出文件必须使用绝对路径，避免落到源运行目录内")
    resolved = target.resolve()
    if resolved == root or root in resolved.parents:
        raise ValueError("导出文件不得写入源运行目录")
    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise ValueError(f"无法写出导出文件：{target}") from exc
    return summary
