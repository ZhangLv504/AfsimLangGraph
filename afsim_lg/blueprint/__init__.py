"""蓝图链路：平台类型 + 组件蓝图 + 全局定义（并行于单文件链路）。

与 `laydown` 的关系是**共用验收、只换装配**：解析、归一化、静态检查、
`mission.exe`、契约/功能/需求/几何/时序检查全部复用 `laydown.build.deploy`，
唯一的差别是 `render_fn` 换成三层装配。两条链路因此可以逐条对比同一需求，
A/B 才有意义。

典型用法：

```python
from afsim_lg.blueprint import deploy_blueprint
report = deploy_blueprint("红方 2 架歼-20 ... 蓝方 2 架 F-35A ...")
```

客户组件只从配置进来（`customer_path`），不经模型：型号与文件由人决定，
7B 负责不了“用哪部雷达”这种事。
"""

from pathlib import Path

from afsim_lg.blueprint.compose import Blueprint, BlueprintRenderer, _patch_checks, compose
from afsim_lg.blueprint.customer import CustomerComponent, load, preflight
from afsim_lg.config import get_settings


def deploy_blueprint(
    requirement: str,
    run_id: str | None = None,
    customer_path: str | Path | None = None,
    root: str | Path | None = None,
    *,
    mode: str | None = None,
    with_behavior: bool = False,
    fallback_to_laydown: bool = True,
) -> dict:
    """按蓝图链路生成并验收一个想定。

    Args:
        requirement: 用户自然语言需求。
        run_id: 指定运行标识；不传时按时间生成（`blueprint-<时间>`）。
        customer_path: 客户组件覆盖表（JSON）；不传表示全部走预设。
        root: 客户组件文件的相对路径基准，默认工程根。
        mode: 生成模式（`laydown` / `tactic`）；默认 None 兼容旧直接调用。
        with_behavior: 兼容参数；当 `mode` 为 None 时控制是否附加行为层。
        fallback_to_laydown: 战术行为失败时是否保底交付纯态势底座。

    Returns:
        与 `laydown.deploy` 同构的报告字典，另含 `chain` / `components` /
        `customer` 三个字段。

    Raises:
        ValueError: 覆盖表结构错误、客户文件缺失、派生基类型不存在。
    """
    from afsim_lg.application.generation import generate
    from afsim_lg.application.requests import GenerationRequest

    root_path = Path(root) if root is not None else get_settings().project_root
    overrides = load(customer_path) if customer_path else {}
    problems = preflight(overrides, root_path)
    if problems:
        # 配置问题重试也不会好，直接带着明确原因早退，别浪费 mission 与修复轮
        raise ValueError("；".join(problems))
    meta: dict = {}
    request = GenerationRequest(
        requirement=requirement,
        run_id=run_id,
        with_behavior=with_behavior,
        render_fn=BlueprintRenderer(overrides, meta, root_path),
        chain="blueprint",
        meta=meta,
        check_patch=lambda checks: _patch_checks(checks, overrides),
        mode=mode,
        output_format="blueprint",
        fallback_to_laydown=fallback_to_laydown,
    )
    return generate(request).to_report_dict()


__all__ = ["Blueprint", "BlueprintRenderer", "compose", "deploy_blueprint"]
