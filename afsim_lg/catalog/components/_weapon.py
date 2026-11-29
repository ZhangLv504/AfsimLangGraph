"""火力装备组件共用注册逻辑。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register


def register_weapon(
    item: str,
    domains: tuple[str, ...],
    evidence: tuple[str, ...],
    acceptance: tuple[str, ...],
) -> None:
    def _build(values: dict) -> ComponentBuild:
        from afsim_lg.laydown.build_ir.weapons import _artillery_weapon_block, _weapon_block

        if item in {"artillery", "rocket", "mortar"}:
            from afsim_lg.laydown.build_ir.common import (
                artillery_table,
                mortar_table,
                rocket_table,
            )

            selector = {"artillery": artillery_table, "rocket": rocket_table, "mortar": mortar_table}[item]
            lines = _artillery_weapon_block(selector(values["weapon_range_km"]))
            return ComponentBuild(component=None, lines=tuple(lines))
        lines = _weapon_block(
            item,
            values["quantity"],
            values["depth"],
            values["increment"],
            cooperative=values["cooperative"],
        )
        return ComponentBuild(component=None, lines=tuple(lines))

    register(
        ComponentDef(
            key=item,
            family=item,
            domains=domains,
            parameters=(
                Parameter("quantity", 2, kind="int", minimum=1, maximum=48),
                Parameter("depth", 2, kind="int", minimum=1, maximum=24),
                Parameter("increment", None, kind="int", minimum=1, maximum=24, nullable=True),
                Parameter("cooperative", False, kind="bool"),
                Parameter("weapon_range_km", None, minimum=0, maximum=500, nullable=True),
            ),
            builder=_build,
            evidence=evidence,
            support_level="supported",
            acceptance=acceptance,
        ),
        default=True,
    )
