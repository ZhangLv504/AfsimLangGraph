"""稳定错误码、路径与修复策略；检查项继续保留旧三键结构。"""

from dataclasses import dataclass
from typing import Literal

RetryAction = Literal["repair", "skip", "abort"]


@dataclass(frozen=True)
class Issue:
    code: str
    path: str
    name: str
    detail: str

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "path": self.path,
            "name": self.name,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class RetryPolicy:
    action: RetryAction
    reason: str


_RULES: tuple[tuple[tuple[str, ...], str, str, RetryAction], ...] = (
    (("行为编译", "行为编译器"), "BEHAVIOR_COMPILER", "behaviors", "abort"),
    (("行为目标", "行为时序", "行为开关机", "行为低空", "行为协同", "行为机动", "行为干扰", "行为残差", "行为通联"), "BEHAVIOR_CAUSALITY", "behaviors", "repair"),
    (("行为",), "BEHAVIOR_FRAGMENT", "behavior.txt", "skip"),
    (("能力边界",), "CAPABILITY_UNSUPPORTED", "capabilities.json", "abort"),
    (("渲染", "静态检查", "mission"), "RENDER_MISSION", "main.txt", "abort"),
    (("装备", "挂载"), "EQUIPMENT_MISMATCH", "platforms[*].equipment", "repair"),
    (("编制",), "ORGANIZATION_MISMATCH", "platforms[*].org_per_unit", "repair"),
    (("数量",), "REQUIREMENT_COUNT", "platforms[*].count", "repair"),
    (("间距", "方位", "航路", "海陆", "平台域", "初始"), "GEOMETRY_MISMATCH", "platforms[*].route", "repair"),
    (("批次", "波次", "时长", "变速"), "TIMING_MISMATCH", "platforms[*].wave_count", "repair"),
    (("卫星", "轨道"), "ORBIT_MISMATCH", "platforms[*].orbit_alt_km", "repair"),
    (("探测", "干扰", "通信", "火力", "事件", "命中", "毁伤", "指标", "雷达", "反辐射", "直瞄", "链路", "压制", "侦察"), "EVENT_EXPECTATION", "events", "repair"),
    # 需求自相矛盾（S1-CON-02）：不是平台结构问题，不进修复轮，也不能落到
    # 通用“需求不符”口径，否则明细会给出“可回灌修复”的错误建议。
    (("需求矛盾", "需求互斥"), "REQUIREMENT_CONFLICT", "requirement", "abort"),
    (("需求",), "REQUIREMENT_MISMATCH", "platforms[*]", "repair"),
)

# 需求矛盾只要求确认，不提供任何可回灌补丁字段。
_CONFLICT_CODES = frozenset({"REQUIREMENT_CONFLICT"})

_PATCH_FIELDS: dict[str, tuple[str, ...]] = {
    "BEHAVIOR_COMPILER": (),
    "BEHAVIOR_CAUSALITY": ("equipment", "route", "weapon_range_km"),
    "BEHAVIOR_FRAGMENT": (),
    "CAPABILITY_UNSUPPORTED": (),
    "RENDER_MISSION": (),
    "EQUIPMENT_MISMATCH": ("equipment", "role", "domain"),
    "ORGANIZATION_MISMATCH": ("count", "org_unit", "org_companies", "org_battalions", "org_per_unit"),
    "REQUIREMENT_COUNT": ("count",),
    "REQUIREMENT_MISMATCH": ("role", "model", "count", "equipment"),
    "GEOMETRY_MISMATCH": ("route", "relative", "heading_deg"),
    "TIMING_MISMATCH": ("wave_count", "wave_interval_sec", "wave_intervals", "wave_start_sec"),
    "ORBIT_MISMATCH": ("route", "orbit_alt_km", "orbit_incl_deg", "orbit_ecc", "orbit_tle"),
    "EVENT_EXPECTATION": ("equipment", "route", "weapon_quantity", "weapon_range_km", "commander"),
    "REQUIREMENT_CONFLICT": (),
    "CHECK_FAILED": (),
}


def classify_check(check: dict) -> Issue:
    name = str(check.get("name") or "未命名检查")
    detail = str(check.get("detail") or "")
    for words, code, path, _ in _RULES:
        if any(word in name for word in words):
            return Issue(code, path, name, detail)
    return Issue("CHECK_FAILED", "checks", name, detail)


def annotate_checks(checks: list[dict]) -> list[dict]:
    """失败项双写稳定 code/path；通过项保持原三键，避免污染 L2 快照。"""
    annotated: list[dict] = []
    for check in checks:
        item = dict(check)
        if not item.get("ok"):
            issue = classify_check(item)
            item.setdefault("code", issue.code)
            item.setdefault("path", issue.path)
        annotated.append(item)
    return annotated


def issues_from_attempt(attempt: dict) -> list[Issue]:
    failed = [check for check in attempt.get("checks") or [] if not check.get("ok")]
    issues = [classify_check(check) for check in failed]
    if not attempt.get("mission", {}).get("ok") and not issues:
        issues.append(
            Issue(
                "RENDER_MISSION",
                "main.txt",
                "mission",
                "；".join((attempt.get("mission") or {}).get("errors") or ["mission.exe 执行失败"]),
            )
        )
    return issues


def retry_policy(issues: list[Issue], mission_ok: bool) -> RetryPolicy:
    if not issues:
        return RetryPolicy("abort", "没有可修复的结构问题") if not mission_ok else RetryPolicy("skip", "验收通过")
    actions = {next(action for words, code, path, action in _RULES if code == issue.code) for issue in issues if issue.code != "CHECK_FAILED"}
    if "abort" in actions:
        # 矛盾需求没有可回灌的补丁，重试原因要说清“改模型无用”，否则诊断会误导向修复轮。
        if actions == {"abort"} and all(issue.code in _CONFLICT_CODES for issue in issues):
            return RetryPolicy("abort", "需求本身矛盾，回灌模型无法修复")
        return RetryPolicy("abort", "渲染或能力边界问题不能回灌模型修复")
    if actions == {"skip"}:
        return RetryPolicy("skip", "行为片段失败由行为层自行重试")
    return RetryPolicy("repair", "结构、需求或事件问题可回灌修复")


def patch_context(laydown, issues: list[Issue]) -> dict:
    fields: set[str] = set()
    for issue in issues:
        fields.update(_PATCH_FIELDS.get(issue.code, ()))
    if not fields:
        return {}
    platforms = []
    for platform in laydown.platforms:
        include = {"name", "side", "role", "domain"}
        include.update(name for name in fields if name in type(platform).model_fields)
        platforms.append(platform.model_dump(include=include))
    return {"platforms": platforms}


def issue_prompt(issues: list[Issue]) -> str:
    return "\n".join(
        f"- {issue.code} @ {issue.path}: {issue.name}（{issue.detail[:160]}）"
        for issue in issues
    )
