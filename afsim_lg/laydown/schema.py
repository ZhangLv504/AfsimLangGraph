"""兵力部署态：结构与确定性渲染。

部署态想定的结构高度模式化——每方若干平台，每个平台落在某个空间域，
带一条航路和一组装备。让模型直接写 AFSIM 代码时，7B 会在块闭合、组件
挂载、类型引用上反复出错；这里把“写代码”换成“填槽位”，代码由模板按
已验证的构件拼出来，模型只负责给出平台、位置、装备这些语义信息。
"""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Side = Literal["red", "blue", "green", "white"]
Domain = Literal["air", "ground", "surface", "subsurface"]
# 探测/侦察/干扰/通信是态势层构件，aam/sam 是火力构件
Equipment = Literal["radar", "eoir", "esm", "jammer", "comm", "aam", "sam"]

# 每方默认的指挥所呼号后缀，渲染时用来生成唯一的平台名
SIDE_LABEL = {"red": "红方", "blue": "蓝方", "green": "绿方", "white": "白方"}


class Waypoint(BaseModel):
    """航路点：十进制度坐标，高度米，速度节。"""

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    alt_m: float = Field(default=0.0, ge=-100, le=40000)
    # 只有首点必须给速度，后续点留空表示沿用上一段
    speed_kts: float | None = Field(default=None, ge=0, le=3000)


class PlatformSpec(BaseModel):
    """一个平台（或一组同型平台）的部署信息。"""

    name: str
    side: Side
    domain: Domain = "air"
    count: int = Field(default=1, ge=1, le=24)
    # 航路为空时按单点部署，渲染成 position + heading
    route: list[Waypoint] = Field(default_factory=list)
    equipment: list[Equipment] = Field(default_factory=list)
    # 是否作为指挥节点加入通信网络；有 comm 需求的阵营至少开一个
    commander: bool = False

    @field_validator("equipment")
    @classmethod
    def dedupe_equipment(cls, value: list[str]) -> list[str]:
        """去掉重复装备，保持声明顺序，避免生成重复组件。"""
        return list(dict.fromkeys(value))


class Laydown(BaseModel):
    """一次部署态想定的完整描述。"""

    scenario: str = ""
    duration_sec: float = Field(default=300.0, gt=0)
    # 所有雷达的工作频率，干扰机按这个频率对准，保证干扰真能生效
    radar_frequency_mhz: float = Field(default=9000.0, gt=0)
    platforms: list[PlatformSpec] = Field(default_factory=list)

    @property
    def sides(self) -> list[str]:
        """想定里出现的阵营，按首次声明顺序。"""
        return list(dict.fromkeys(p.side for p in self.platforms))

    def of_side(self, side: str) -> list[PlatformSpec]:
        """取某一方的全部平台。"""
        return [p for p in self.platforms if p.side == side]

    def has_equipment(self, side: str, item: str) -> bool:
        """某一方是否装备了某类装备。"""
        return any(item in p.equipment for p in self.of_side(side))
