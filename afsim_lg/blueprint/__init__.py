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

from afsim_lg.blueprint.compose import Blueprint, compose
from afsim_lg.blueprint.customer import CustomerComponent, load, preflight
from afsim_lg.config import get_settings
from afsim_lg.laydown.build import deploy, new_run_id
from afsim_lg.laydown.schema import Laydown

class BlueprintRenderer:
    """可调用的三层渲染器，同时把组件清单写回报告的 meta。

    `deploy` 只认 `(Laydown) -> dict[文件名, 内容]`，但报告需要知道用了哪些
    组件、哪些槽位被客户接管。用一个可调用对象把统计信息挂在调用方传入的
    字典上，比让 `deploy` 感知蓝图概念更干净。
    """

    def __init__(
        self,
        overrides: dict[str, CustomerComponent],
        meta: dict,
        root: Path | None = None,
    ) -> None:
        self.overrides = overrides
        self.meta = meta
        self.root = root

    def __call__(self, laydown: Laydown) -> dict[str, str]:
        blueprint = compose(laydown, self.overrides, self.root)
        self.meta["components"] = list(blueprint.components)
        self.meta["customer"] = blueprint.overrides
        return blueprint.files


def _patch_checks(checks: list[dict], overrides: dict[str, CustomerComponent]) -> list[dict]:
    """客户组件接管雷达后，把“探测距离”从数值比对降级为说明。

    客户雷达的探测性能我们并不知道（也不该替客户声明）。继续拿需求的公里数
    去比 `radar_range_km`，等于用一个我们自己编的数字否掉客户的装备；而
    「雷达探测」这条仍然有效——它验的是“客户雷达真的在出航迹”。
    """
    if not overrides:
        return checks
    patch_radar = "radar" in overrides
    patched: list[dict] = []
    for check in checks:
        if patch_radar and check["name"] == "探测距离":
            item = overrides["radar"]
            patched.append(
                {
                    "name": "探测距离",
                    "ok": True,
                    "detail": (
                        f"客户组件 {item.type_name} 接管雷达，未校验数值"
                        f"（原检查：{check['detail']}）"
                    ),
                }
            )
            continue
        patched.append(check)
    detail = "；".join(
        f"{slot} → {item.type_name}" + (f"（派生自 {item.base}）" if item.base else "")
        for slot, item in sorted(overrides.items())
    )
    patched.append({"name": "客户组件", "ok": True, "detail": detail})
    return patched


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
    root_path = Path(root) if root is not None else get_settings().project_root
    overrides = load(customer_path) if customer_path else {}
    problems = preflight(overrides, root_path)
    if problems:
        # 配置问题重试也不会好，直接带着明确原因早退，别浪费 mission 与修复轮
        raise ValueError("；".join(problems))
    meta: dict = {}
    return deploy(
        requirement,
        run_id or new_run_id("blueprint"),
        with_behavior=with_behavior,
        render_fn=BlueprintRenderer(overrides, meta, root_path),
        chain="blueprint",
        meta=meta,
        check_patch=lambda checks: _patch_checks(checks, overrides),
        mode=mode,
        output_format="blueprint",
        fallback_to_laydown=fallback_to_laydown,
    )


__all__ = ["Blueprint", "BlueprintRenderer", "compose", "deploy_blueprint"]
