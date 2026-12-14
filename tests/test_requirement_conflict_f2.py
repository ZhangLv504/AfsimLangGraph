"""S1 F2：矛盾需求（静默 × 连续搜索）显式披露与“全程保持”误判修复。

覆盖三件事：
1. 「同一时段静默 + 连续主动搜索」判为需求自相矛盾，入口硬拦并要求确认；
2. 「全程保持」只有后接编队对象才是动态队形保持，不再把 EMCON 要求误判成编队；
3. 合法时序（先静默后开机）、跨阵营与本项目其余样本不产生冲突误报。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.application import GenerationDeps, GenerationRequest, GenerationService
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.domain.requirement.extract_formation import extract_formation
from afsim_lg.issues import classify_check, patch_context, retry_policy
from afsim_lg.laydown.capability import scan

# 样本原文：S1-CON-02（矛盾需求，静默与连续搜索同一时段互斥）
CONFLICT_TEXT = (
    "红方 2 架战斗机在 30 度北 120 度东空域巡逻，"
    "全程保持雷达静默，同时连续开启雷达搜索，仿真 300 秒"
)


def _categories(text: str) -> list[tuple[str, str]]:
    return [(flag.status, flag.category) for flag in extract_capability_flags(text)]


def test_emcon_conflict_is_hard_blocked():
    """静默与连续搜索同时成立时只报一条冲突硬拦，不附带编队要求。"""
    flags = extract_capability_flags(CONFLICT_TEXT)
    conflicts = [flag for flag in flags if flag.category == "emcon_conflict"]
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.status == "unsupported"
    assert conflict.blocking == "hard"
    assert "互斥" in conflict.reason and "请确认" in conflict.reason
    # 冲突引用要覆盖两侧原文，便于报告回查
    assert "雷达静默" in CONFLICT_TEXT[conflict.ref.start : conflict.ref.end]
    assert "搜索" in CONFLICT_TEXT[conflict.ref.start : conflict.ref.end]
    assert not [flag for flag in flags if flag.category == "formation_holding"]

    report = scan(CONFLICT_TEXT)
    assert [item.category for item in report.hard] == ["emcon_conflict"]


@pytest.mark.parametrize(
    "text",
    [
        # 只静默、不搜索：能力近似披露即可，不构成矛盾
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，全程保持雷达静默，仿真 300 秒",
        # 先静默后开机：合法时序
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，前 60 秒雷达静默，随后开启雷达搜索，仿真 300 秒",
        # 发现目标后解除静默：有明确解除条件
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，全程保持雷达静默，发现目标后开启雷达搜索，仿真 300 秒",
        # 跨阵营：蓝方搜索不违反红方静默
        "红方战斗机雷达静默，蓝方雷达连续搜索，仿真 300 秒",
        # 被否定的搜索不是主动搜索证据
        "红方战斗机全程保持雷达静默，关闭雷达搜索，仿真 300 秒",
    ],
)
def test_non_conflicting_emcon_variants_have_no_conflict_flag(text: str):
    """合法时序、跨阵营与否定写法都不得触发矛盾硬拦。"""
    assert "emcon_conflict" not in [category for _, category in _categories(text)]


def test_holding_requires_formation_object():
    """「全程保持」后接编队对象才是动态保持；后接 EMCON 对象只是持续状语。"""
    holding = "红方 4 架战斗机以楔形编队飞行，间距 5 公里，并在飞行中动态保持队形，仿真 180 秒"
    assert ("approximated", "formation_holding") in _categories(holding)
    assert ("approximated", "formation_holding") in _categories(
        "红方 4 架战斗机以楔形编队飞行，全程保持队形，仿真 180 秒"
    )

    for text in (
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，全程保持雷达静默，仿真 300 秒",
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，全程保持高度 8000 米，仿真 300 秒",
    ):
        assert "formation_holding" not in [category for _, category in _categories(text)]


@pytest.mark.parametrize(
    "text",
    [
        "红方 1 架战斗机在 30 度北 120 度东空域巡逻；仿真 60 秒",
        "红方 1 架战斗机电磁静默接近蓝方 1 架战斗机，仿真 120 秒",
        "红方 3 架战斗机在 30 度北 120 度东空域巡逻，仿真 600 秒",
    ],
)
def test_baseline_samples_stay_clean(text: str):
    """既有 S1 样本不因新的矛盾判定产生新增披露。"""
    assert "emcon_conflict" not in [category for _, category in _categories(text)]


def _deps(tmp_path: Path) -> GenerationDeps:
    """硬拦路径只需要设置与网关；网关留空，误入解析会立刻失败。"""
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    return GenerationDeps(
        get_settings=lambda: settings,
        get_gateway=lambda: FakeGateway(),
    )


def test_generation_reports_conflict_without_calling_model(tmp_path: Path):
    """冲突在解析前硬拦：0 次模型调用、无工程产物，报告直接要求确认。"""
    service = GenerationService(deps=_deps(tmp_path))

    result = service.generate(GenerationRequest(requirement=CONFLICT_TEXT, mode="laydown"))

    assert result.status == "unsupported"
    assert result.deliverable is False
    assert result.report["error_code"] == "REQUIREMENT_CONFLICT"
    assert result.report["fail_reason"].startswith("需求矛盾：")
    assert "互斥" in result.report["fail_reason"]
    assert result.report["attempts"] == 0
    assert result.model_calls == ()
    assert not (result.run_dir / "main.txt").exists()

    checks = result.report["checks"]
    assert [item["name"] for item in checks] == ["需求矛盾"]
    assert checks[0]["ok"] is False
    assert result.report["capabilities"]["blocking"] == {"hard": 1, "soft": 0}


def test_capability_hard_block_keeps_original_wording(tmp_path: Path):
    """能力缺口仍报「能力边界不支持」，不被矛盾口径覆盖。"""
    service = GenerationService(deps=_deps(tmp_path))

    result = service.generate(
        GenerationRequest(requirement="红方 1 座空间站轨道巡逻，仿真 120 秒", mode="laydown")
    )

    assert result.report["error_code"] == "CAPABILITY_HARD_UNSUPPORTED"
    assert result.report["fail_reason"].startswith("能力边界不支持：")
    assert [item["name"] for item in result.report["checks"]] == ["能力边界"]


@pytest.mark.parametrize(
    "clause",
    [
        "全程保持队形",
        "全程保持 队形",
        "全程保持间距",
        "全程保持10米间距",
        "全程保持固定间距",
        "全程保持 10 米 固定 间距",
        "全程保持原有相对位置",
        "保持 队形",
    ],
)
def test_holding_survives_space_number_and_modifier(clause: str):
    """复核 P1-01：插空格、数值或修饰词后保持要求不得丢失（两处抽取同口径）。"""
    text = f"红方 4 架战斗机以楔形编队飞行，{clause}，仿真 180 秒"

    assert "formation_holding" in [flag.category for flag in extract_capability_flags(text)]
    facts = extract_formation(text)
    assert facts and all(fact.holding for fact in facts)


@pytest.mark.parametrize("clause", ["全程保持高度", "全程保持雷达静默", "全程保持"])
def test_holding_still_rejects_non_formation_objects(clause: str):
    """复核 P1-01：对象词表之外的“全程保持”不得回退成动态保持要求。"""
    text = f"红方 4 架战斗机以楔形编队飞行，{clause}，仿真 180 秒"

    assert "formation_holding" not in [
        flag.category for flag in extract_capability_flags(text)
    ]
    facts = extract_formation(text)
    assert facts and not any(fact.holding for fact in facts)


def test_conflict_issue_matches_top_level_error_code(tmp_path: Path):
    """复核 P2-01：明细 code/path/重试建议必须与顶层 REQUIREMENT_CONFLICT 一致。"""
    service = GenerationService(deps=_deps(tmp_path))

    result = service.generate(GenerationRequest(requirement=CONFLICT_TEXT, mode="laydown"))

    report = result.report
    assert report["error_code"] == "REQUIREMENT_CONFLICT"
    assert [item["code"] for item in report["issues"]] == ["REQUIREMENT_CONFLICT"]
    assert [item["path"] for item in report["issues"]] == ["requirement"]
    assert [item["code"] for item in report["checks"]] == ["REQUIREMENT_CONFLICT"]

    issue = classify_check(report["checks"][0])
    policy = retry_policy([issue], mission_ok=False)
    assert policy.action == "abort"
    assert "矛盾" in policy.reason
    assert patch_context(None, [issue]) == {}