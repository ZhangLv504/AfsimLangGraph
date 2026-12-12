"""GUI 的只读数据适配层。

界面里的枚举、标签、门禁状态和资产统计全部从代码权威表推导（角色目录、
`domain.tactics`、`assets.catalog`、manifest 报告），不在窗口里另写一份。
这样后端扩能力时，GUI 不需要跟着改硬编码。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from afsim_lg.application.formats import format_labels

SIDE_ORDER = ("red", "blue", "green", "white")
SIDE_LABELS = {"red": "红方", "blue": "蓝方", "green": "绿方", "white": "白方"}


def side_sort_key(value: object) -> tuple[int, str]:
    """阵营展示顺序：红、蓝、绿、白，未知值排最后。"""
    text = str(value or "")
    return (
        SIDE_ORDER.index(text) if text in SIDE_ORDER else len(SIDE_ORDER),
        text,
    )

SELECTOR_LABELS = {
    "side": "阵营",
    "group": "平台组",
    "slot": "实例槽位",
    "trigger_target": "触发目标",
    "nearest_hostile": "最近敌方",
}

# 与 domain.tactics.TriggerType 对齐；新增触发类型时这里同步补齐
TRIGGER_LABELS = {
    "on_start": "仿真开始",
    "on_time": "到达时刻",
    "on_interval": "周期触发",
    "on_detect": "建立探测",
    "on_in_range": "进入射程",
    "on_track_received": "收到共享航迹",
    "on_message_received": "收到消息",
    "on_under_attack": "遭受攻击",
    "on_track_lost": "航迹丢失",
}

# 与 domain.tactics.ActionOp 对齐
ACTION_LABELS = {
    "set_altitude_profile": "设置高度剖面",
    "sensor_off": "关闭传感器",
    "sensor_on": "开启传感器",
    "hold_fire": "保持停火",
    "engage_target": "交战",
    "share_track": "共享航迹",
    "send_message": "发送消息",
    "maneuver_intercept": "截击机动",
    "maneuver_escort": "伴随机动",
    "maneuver_evade": "规避机动",
    "jam_on": "开启干扰",
    "jam_off": "关闭干扰",
    "cease_fire": "停止射击",
    "assign_task": "分配任务",
    "set_speed_profile": "设置速度剖面",
    "maneuver_orbit": "盘旋机动",
}

MODE_LABELS = {
    "laydown": "纯态势必达（laydown）",
    "tactic": "战术行为（tactic）",
}

HISTORICAL_MODE_LABELS = {
    **MODE_LABELS,
    "standard": "标准（历史 standard）",
    "pure": "纯净基础（历史 pure）",
    "legacy": "行为兜底（历史 legacy）",
}

FORMAT_LABELS = format_labels()

BEHAVIOR_LAYER_LABELS = {
    "none": "无行为（none）",
    "L1_macro": "L1 受控宏",
    "L2_atomic": "L2 原子积木",
    "L3_free": "L3 自由脚本",
    "degraded": "行为降级回退",
}

CHAIN_LABELS = {
    "single": "单文件（single）",
    "blueprint": "三层蓝图（blueprint）",
    "laydown": "部署态（laydown）",
    "auto": "自动（历史 build）",
    "asset": "资产基线（asset）",
}

STATUS_LABELS = {
    "passed": "通过",
    "degraded": "降级交付",
    "unsupported": "不支持",
    "failed": "失败",
    "approximated": "近似（历史）",
}

_STATUS_COLORS = {
    "passed": "#15803d",
    "degraded": "#d97706",
    "approximated": "#a16207",
    "unsupported": "#c2410c",
    "failed": "#b91c1c",
}


def status_color(status: str) -> str:
    """状态对应的文字颜色；未知状态按失败色处理。"""
    return _STATUS_COLORS.get(status, "#475569")


def mode_label(value: object) -> str:
    text = str(value or "").strip()
    return HISTORICAL_MODE_LABELS.get(text, text or "—")


def format_label(value: object) -> str:
    text = str(value or "").strip()
    if text in FORMAT_LABELS:
        return FORMAT_LABELS[text]
    return CHAIN_LABELS.get(text, text or "—")


def degradation_rows(report: dict) -> list[dict[str, str]]:
    """提取结构化降级说明；旧报告缺少字段时返回空列表。"""
    rows: list[dict[str, str]] = []
    for item in report.get("degradations") or []:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "code": str(item.get("code") or ""),
                "stage": str(item.get("stage") or ""),
                "detail": str(item.get("detail") or ""),
                "source": str(item.get("source") or ""),
            }
        )
    return rows


def side_label(value: object) -> str:
    text = str(value or "")
    return SIDE_LABELS.get(text, text or "—")


def _equipment_label(item: object) -> str:
    if isinstance(item, dict):
        family = item.get("family") or item.get("name") or ""
        params = item.get("params") or {}
        if params:
            return f"{family}({','.join(sorted(params))})"
        return str(family)
    return str(item)


def format_selector(selector: object) -> str:
    if not isinstance(selector, dict):
        return "—"
    kind = str(selector.get("kind") or "")
    parts = [SELECTOR_LABELS.get(kind, kind or "—")]
    side = selector.get("side")
    if side:
        parts.append(side_label(side))
    platform = selector.get("platform_name")
    if platform:
        parts.append(str(platform))
    slot = selector.get("slot")
    if slot:
        parts.append(str(slot))
    return " / ".join(parts)


def format_trigger(trigger: object) -> str:
    if not isinstance(trigger, dict):
        return "—"
    kind = str(trigger.get("type") or "")
    parts = [TRIGGER_LABELS.get(kind, kind or "—")]
    if trigger.get("time_sec") is not None:
        parts.append(f"{trigger['time_sec']:g}s")
    if trigger.get("interval_sec") is not None:
        parts.append(f"每 {trigger['interval_sec']:g}s")
    if trigger.get("range_km") is not None:
        parts.append(f"{trigger['range_km']:g}km")
    if trigger.get("observer"):
        parts.append(f"观察者={format_selector(trigger['observer'])}")
    if trigger.get("target"):
        parts.append(f"目标={format_selector(trigger['target'])}")
    return "；".join(parts)


def format_action(action: dict) -> str:
    op = str(action.get("op") or "")
    parts = [ACTION_LABELS.get(op, op or "—")]
    for key, label in (
        ("target", "目标"),
        ("protect", "保护对象"),
        ("sensor", "传感器"),
        ("weapon", "武器"),
        ("message_type", "消息"),
        ("profile", "剖面"),
    ):
        value = action.get(key)
        if value:
            rendered = (
                format_selector(value) if key in {"target", "protect"} else str(value)
            )
            parts.append(f"{label}={rendered}")
    for key, label, unit in (
        ("altitude_m", "高度", "m"),
        ("speed_mps", "速度", "m/s"),
        ("duration_sec", "持续", "s"),
        ("count", "次数", ""),
        ("interval_sec", "间隔", "s"),
        ("frequency_mhz", "频率", "MHz"),
        ("bandwidth_mhz", "带宽", "MHz"),
    ):
        value = action.get(key)
        if value is not None:
            parts.append(f"{label}={value:g}{unit}")
    return "；".join(parts)


def _preferred_alias(macro: object, key: str) -> str:
    """宏的展示名：优先含中文且带型号缩写的别名，其次最短，保证确定性。"""
    aliases = list(getattr(macro, "aliases", ()) or ())
    if not aliases:
        return key
    return max(
        aliases,
        key=lambda item: (
            any("\u4e00" <= ch <= "\u9fff" for ch in item),
            sum(ch.isascii() and ch.isalnum() for ch in item),
            -len(item),
        ),
    )


@lru_cache(maxsize=1)
def tier3_rows() -> tuple[dict[str, Any], ...]:
    """第 3 梯队门禁：状态直接取宏的 grounding_level，不再由界面猜。"""
    from afsim_lg.domain.tactics import TACTIC_MACRO_BY_KEY, TIER3_GATES

    rows: list[dict[str, Any]] = []
    for key, reason in TIER3_GATES.items():
        macro = TACTIC_MACRO_BY_KEY.get(key)
        level = str(getattr(macro, "grounding_level", "unsupported"))
        status = {
            "exact": "已准入（exact）",
            "approximated": "近似开放（approximated）",
        }.get(level, "未开放")
        rows.append(
            {
                "key": key,
                "label": _preferred_alias(macro, key),
                "tier": int(getattr(macro, "tier", 3)),
                "level": level,
                "status": status,
                "reason": reason,
            }
        )
    return tuple(rows)


@lru_cache(maxsize=1)
def asset_catalog():
    """统一资产库（进程内只读缓存）。"""
    from afsim_lg.assets.catalog import PlatformCatalog

    return PlatformCatalog.load()


@lru_cache(maxsize=1)
def weapon_count() -> int:
    from afsim_lg.assets.catalog import WeaponCatalog

    return len(WeaponCatalog.load())


@lru_cache(maxsize=1)
def role_count() -> int:
    from afsim_lg.laydown.roles import ROLES

    return len(ROLES)


def asset_summary_text() -> str:
    """资产库一行摘要：总数、分层、武器数与按域分布。"""
    catalog = asset_catalog()
    summary = catalog.summary()
    by_tier = summary.get("by_tier") or {}
    by_domain = summary.get("by_domain") or {}
    domains = "、".join(f"{key} {value}" for key, value in sorted(by_domain.items()))
    return (
        f"平台 {summary.get('total', len(catalog))}"
        f"（curated {by_tier.get('curated', 0)} / corpus {by_tier.get('corpus', 0)}），"
        f"武器 {weapon_count()} 型；域：{domains or '—'}"
    )


def asset_rows() -> list[dict[str, Any]]:
    """资产库表格行，curated 优先。"""
    rows: list[dict[str, Any]] = []
    for profile in asset_catalog():
        rows.append(
            {
                "key": profile.key,
                "label": profile.label,
                "tier": profile.tier,
                "domain": profile.domain,
                "role": profile.role_id or profile.role_key or "—",
                "equipment": "、".join(
                    dict.fromkeys(
                        (*profile.default_equipment, *profile.extra_equipment)
                    )
                )
                or "—",
                "sensors": len(profile.sensors),
                "corpus_id": profile.corpus_id or "",
            }
        )
    rows.sort(key=lambda item: (0 if item["tier"] == "curated" else 1, item["key"]))
    return rows


def platform_rows(laydown: dict) -> list[dict[str, Any]]:
    """本次运行的平台行；asset_key / model_mention 缺失时留空，不猜。"""
    rows: list[dict[str, Any]] = []
    for item in laydown.get("platforms") or []:
        equipment = item.get("equipment") or []
        rows.append(
            {
                "name": str(item.get("name") or ""),
                "side": str(item.get("side") or ""),
                "role": str(item.get("role") or "—"),
                "model": str(item.get("model") or ""),
                "mention": str(item.get("model_mention") or ""),
                "asset_key": str(item.get("asset_key") or ""),
                "domain": str(item.get("domain") or ""),
                "count": item.get("count", 1),
                "equipment": "、".join(_equipment_label(one) for one in equipment)
                or "—",
                "waypoints": len(item.get("route") or []),
            }
        )
    return rows


def collect_fallbacks(report: dict) -> list[str]:
    """默认兜底原因：manifest 顶层 + 检查项上的 fallback 标记，去重保序。"""
    reasons: list[str] = []

    def add(text: object) -> None:
        value = str(text or "").strip()
        if value and value not in reasons:
            reasons.append(value)

    for item in report.get("default_fallbacks") or []:
        add(item)
    for check in report.get("checks") or []:
        if check.get("fallback"):
            add(check.get("detail"))
    return reasons


def capability_rows(report: dict) -> list[dict[str, Any]]:
    capabilities = report.get("capabilities") or {}
    rows: list[dict[str, Any]] = []
    for item in capabilities.get("items") or []:
        rows.append(
            {
                "status": str(item.get("status") or "info"),
                "category": str(item.get("category") or ""),
                "text": str(item.get("text") or ""),
                "reason": str(item.get("reason") or ""),
                "blocking": "硬拦"
                if item.get("blocking") == "hard"
                else ("软拦" if item.get("blocking") == "soft" else ""),
                "afsim_side": str(item.get("afsim_side") or ""),
            }
        )
    order = {"unsupported": 0, "approximated": 1, "supported": 2}
    rows.sort(key=lambda item: (order.get(item["status"], 3), item["category"]))
    return rows


def warning_rows(report: dict) -> list[dict[str, Any]]:
    """显式告警：优先读 manifest 的 warnings，旧报告回退到检查项。"""
    warnings = report.get("warnings")
    if warnings:
        return [
            {
                "name": str(item.get("name") or ""),
                "code": str(item.get("code") or ""),
                "detail": str(item.get("detail") or ""),
            }
            for item in warnings
        ]
    return [
        {
            "name": str(item.get("name") or ""),
            "code": str(item.get("code") or ""),
            "detail": str(item.get("detail") or ""),
        }
        for item in report.get("checks") or []
        if item.get("severity") == "warning"
    ]


def issue_rows(report: dict) -> list[dict[str, Any]]:
    return [
        {
            "code": str(item.get("code") or ""),
            "path": str(item.get("path") or ""),
            "name": str(item.get("name") or ""),
            "detail": str(item.get("detail") or ""),
        }
        for item in report.get("issues") or []
    ]


def decision_rows(report: dict) -> list[dict[str, Any]]:
    """归一化决策：只保留真正发生变更或有说明的 Pass。"""
    decisions = report.get("decisions") or {}
    passes = decisions.get("passes") or []
    rows: list[dict[str, Any]] = []
    for item in passes:
        changed = list(item.get("changed_paths") or [])
        notes = list(item.get("notes") or [])
        if not changed and not notes:
            continue
        rows.append(
            {
                "name": str(item.get("name") or ""),
                "kind": str(item.get("kind") or ""),
                "changed_paths": changed,
                "notes": notes,
            }
        )
    return rows


def decision_total(report: dict) -> int:
    decisions = report.get("decisions") or {}
    return len(decisions.get("passes") or [])


def recent_runs(runs_dir: Path, limit: int = 15) -> list[dict[str, Any]]:
    """最近运行：只按 manifest/asset_report 的修改时间排序，不解析大文件。

    报告在用户点“载入”时才读取，避免每次开窗都把几十份 manifest 读一遍。
    """
    if not runs_dir.is_dir():
        return []
    candidates: list[tuple[float, Path, str]] = []
    for path in runs_dir.iterdir():
        if not path.is_dir():
            continue
        for name, kind in (("manifest.json", "run"), ("asset_report.json", "asset")):
            target = path / name
            if target.is_file():
                try:
                    candidates.append((target.stat().st_mtime, path, kind))
                except OSError:
                    continue
                break
    candidates.sort(key=lambda item: item[0], reverse=True)
    rows: list[dict[str, Any]] = []
    for mtime, path, kind in candidates[:limit]:
        rows.append(
            {
                "run_id": path.name,
                "kind": kind,
                "chain": "asset" if kind == "asset" else "laydown",
                "path": str(path),
                "mtime": mtime,
            }
        )
    return rows


def load_manifest(run_dir: Path) -> dict | None:
    """读取 run 目录下的 manifest；损坏文件按缺失处理，不阻塞界面。"""
    path = Path(run_dir) / "manifest.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def report_json(report: dict) -> str:
    """整份报告 JSON；序列化失败时退回字符串化，保证界面不崩。"""
    try:
        return json.dumps(report, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(report)
