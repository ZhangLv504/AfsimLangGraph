"""部署结构归一化入口与决策留痕。"""

import json
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.render import total_instances
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.pipeline import DecisionLog
from afsim_lg.laydown.count_hint import _platform_count_hint_from_spec


def _normalize(laydown: Laydown, spec: RequirementSpec) -> DecisionLog:
    """把模型给的结构按事实纠正一遍，顺序不能随意调换。

    先按机型定角色与包线（机型比角色具体，角色由机型反推），再按角色补齐
    域与必备装备，然后裁掉越界装备、落火力参数、清航路，最后才处理相对位置
    与航向——几何修正必须基于最终的位置。

    Args:
        laydown: 部署结构，就地修改。
        spec: 本次部署唯一的需求事实来源。

    Returns:
        本次归一化的逐 pass 决策留痕。
    """
    decision_log = run_pipeline(laydown, spec)

    # 需求总数与部署总数不一致时留痕：少给由解析阶段的重试拦截，
    # 多给目前不判失败（需求没逐个点名时多出来的通常是隐含部署），
    # 但必须能在报告里查到，否则“2 架写成 4 架”会静默通过。
    hint = _platform_count_hint_from_spec(spec)
    if hint:
        actual = sum(total_instances(platform) for platform in laydown.platforms)
        if actual > hint:
            note = (
                f"需求数到 {hint} 个平台，部署 {actual} 个；"
                "多出的可能是隐含部署，也可能是模型多给"
            )
            # 归一化重跑不得重复留痕（幂等审计口径），已存在则跳过
            if note not in laydown.auto_notes:
                laydown.auto_notes.append(note)
                decision_log.record_note("count_hint", note)
    return decision_log


def _decisions(laydown: Laydown) -> dict:
    log = getattr(laydown, "_decision_log", None)
    return log.as_dict() if log is not None else {"version": 1, "passes": []}


def _write_decisions(run_dir, laydown: Laydown) -> None:
    (run_dir / "decisions.json").write_text(
        json.dumps(_decisions(laydown), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
