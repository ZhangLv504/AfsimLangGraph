"""机型目录：把“歼-20 / F-35A”映射成角色、雷达特征、传感器与飞行包线。

`roles.py` 回答的是“这是哪一类平台”（战斗机/预警机/无人机），一个类别覆盖
几十种机型，包线只能取交集；真实想定里用户点名的却是具体机型（“红方 2 架
歼-20”），而两型同属 fighter 也可能在雷达特征上差两个数量级。这一层补上
“机型”，让解析、校验与渲染能共用同一份事实。

**数值口径（决定了这张表怎么用）**

- `radar_rcs_m2` 是**迎头量级**的公开估计值，不是实测数据，也不区分姿态角。
  AFSIM 的 `radar_signature` 支持方位角分档，这里刻意只用单值：多分档需要
  每个机型一套表，维护成本远超当前收益。
- `radar_range_km` 是“对 1 m² 目标”的探测距离，对应 AFSIM 的
  `one_m2_detect_range`，不是“对任何目标都能看这么远”。实际发现距离约为
  `range × RCS^0.25`：200 km 的雷达看 0.005 m² 的目标只有约 53 km。
- 两个字段都允许为 `None`：留空表示沿用模板默认（80 nm 雷达、引擎默认签名），
  行为与加机型之前完全一致。

**受控实验（2026-11-22，60 km 迎头，80 nm 雷达）**

| 目标雷达特征 | 首次探测 SNR | 是否建立航迹 |
| --- | --- | --- |
| 未定义（引擎默认） | 48.72 dB | 是 |
| `1000 m^2` | 48.72 dB | 是 |
| `10 m^2` | 28.72 dB | 是 |
| `0.05 m^2` | 5.71 dB | 是 |
| `0.005 m^2` | −4.29 dB | 否（约 39 km 才建立） |

结论有两条：其一，AFSIM 未定义签名时等效于 **1000 m²**，现行所有平台都是
“特大目标”，所以加机型必须是**可选开关**，否则老想定的探测结果会整体变差；
其二，SNR 与 RCS 严格成正比，表里的数值可以直接按上面的公式自查。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class PlatformModel:
    """一种具体机型的固定属性。

    `role` 指向 `roles.py` 的角色 key：机型决定“具体是谁”，角色决定“归哪一类”，
    因此机型条目不重复描述域与必备装备的通用规则，只补角色给不出的东西。
    """

    key: str
    label: str
    # 需求或平台名里可能出现的写法；匹配前会去掉空格、下划线与连字符
    aliases: tuple[str, ...]
    role: str
    # 迎头雷达特征（m^2）；None 表示沿用引擎默认（等效 1000 m^2）
    radar_rcs_m2: float | None = None
    # 对 1 m^2 目标的探测距离（km）；None 表示沿用模板默认 80 nm
    radar_range_km: float | None = None
    # 机型包线；None 表示沿用角色包线
    alt_m: tuple[float, float] | None = None
    speed_kts: tuple[float, float] | None = None
    # 机型固有传感器（不含火力：火力一律由需求决定，见 `_prune_equipment`）
    equipment: tuple[str, ...] = ()


MODELS: tuple[PlatformModel, ...] = (
    PlatformModel(
        "j20", "歼-20",
        ("歼20", "歼-20", "威龙", "j20", "j-20"),
        "fighter", 0.05, 200.0, (5000.0, 18000.0), (350.0, 1300.0),
        ("esm",),
    ),
    PlatformModel(
        "j16", "歼-16",
        ("歼16", "歼-16", "j16", "j-16"),
        "fighter", 3.0, 150.0, (3000.0, 18000.0), (300.0, 1300.0),
        ("esm",),
    ),
    PlatformModel(
        "j10c", "歼-10C",
        ("歼10c", "歼-10c", "j10c", "j-10c", "歼10", "歼-10"),
        "fighter", 1.0, 130.0, (3000.0, 18000.0), (300.0, 1200.0),
    ),
    PlatformModel(
        "kj500", "空警-500",
        ("空警500", "空警-500", "kj500", "kj-500"),
        "awacs", 60.0, 350.0, (7000.0, 10400.0), (300.0, 480.0),
        ("esm",),
    ),
    PlatformModel(
        "wl2", "翼龙-2",
        ("翼龙2", "翼龙-2", "wl2", "wl-2", "翼龙"),
        "uav", 0.2, 50.0, (3000.0, 9000.0), (110.0, 200.0),
        ("eoir", "comm"),
    ),
    PlatformModel(
        "f35a", "F-35A",
        ("f35", "f-35", "f35a", "f-35a", "闪电ii"),
        "fighter", 0.005, 150.0, (3000.0, 15000.0), (350.0, 700.0),
        ("eoir", "esm"),
    ),
    PlatformModel(
        "f22a", "F-22A",
        ("f22", "f-22", "f22a", "f-22a", "猛禽"),
        "fighter", 0.0002, 210.0, (5000.0, 19800.0), (350.0, 1300.0),
    ),
    PlatformModel(
        "f15e", "F-15E",
        ("f15e", "f-15e", "f15", "f-15", "攻击鹰"),
        "fighter", 5.0, 160.0, (3000.0, 18000.0), (350.0, 1400.0),
    ),
    PlatformModel(
        "e2d", "E-2D",
        ("e2d", "e-2d", "鹰眼"),
        "awacs", 40.0, 300.0, (7000.0, 10500.0), (250.0, 350.0),
        ("esm",),
    ),
    PlatformModel(
        "mq9", "MQ-9",
        ("mq9", "mq-9", "死神"),
        "uav", 0.3, 60.0, (3000.0, 15000.0), (150.0, 240.0),
        ("eoir", "comm"),
    ),
    # 加油机：机身大、RCS 高，机上只有通信与导航雷达；空中加油本身不在模型里
    # （2.9 的 WSF_TANKED_FUEL 是 NOT-AVAILABLE），这里只落平台层与机型事实
    PlatformModel(
        "hy6", "轰油-6",
        ("轰油6", "轰油-6", "hy6", "hy-6"),
        "tanker", 80.0, 120.0, (6000.0, 12000.0), (300.0, 480.0),
    ),
    PlatformModel(
        "kc135r", "KC-135R",
        ("kc135", "kc-135", "kc135r", "kc-135r", "同温层加油机"),
        "tanker", 100.0, 130.0, (6000.0, 12000.0), (300.0, 500.0),
    ),
    PlatformModel(
        "kc46a", "KC-46A",
        ("kc46", "kc-46", "kc46a", "kc-46a", "飞马座"),
        "tanker", 60.0, 150.0, (6000.0, 12500.0), (300.0, 520.0),
    ),
    # 直升机：旋翼机包线比固定翼窄得多，低空低速；武装型带光电
    PlatformModel(
        "z9", "直-9",
        ("直9", "直-9", "z9", "z-9"),
        "helicopter", 5.0, 40.0, (30.0, 3000.0), (0.0, 160.0),
        ("eoir",),
    ),
    PlatformModel(
        "z10", "直-10",
        ("直10", "直-10", "z10", "z-10", "霹雳火"),
        "helicopter", 3.0, 30.0, (30.0, 3000.0), (0.0, 170.0),
        ("eoir",),
    ),
    PlatformModel(
        "z20", "直-20",
        ("直20", "直-20", "z20", "z-20"),
        "helicopter", 6.0, 40.0, (30.0, 4000.0), (0.0, 180.0),
    ),
    PlatformModel(
        "ah64e", "AH-64E",
        ("ah64", "ah-64", "ah64e", "ah-64e", "阿帕奇"),
        "helicopter", 4.0, 30.0, (30.0, 3000.0), (0.0, 160.0),
        ("eoir",),
    ),
    PlatformModel(
        "mi17", "Mi-17",
        ("mi17", "mi-17", "米17", "米-17"),
        "helicopter", 8.0, 30.0, (30.0, 4000.0), (0.0, 150.0),
    ),
    # 电子侦察船：大船体、RCS 高，本身不开雷达（被动收信号）
    PlatformModel(
        "type815a", "815A 电子侦察船",
        ("815a", "815型"),
        "recon_ship", 2000.0, None, None, None,
        ("esm", "eoir"),
    ),
)

MODEL_BY_KEY = {model.key: model for model in MODELS}


def model_by_key(key: str | None) -> PlatformModel | None:
    """按 key 取机型；未知 key 返回 None。"""
    return MODEL_BY_KEY.get((key or "").strip().lower())


def _normalize(text: str) -> str:
    """去掉分隔符并转小写，让“歼-20 / 歼 20 / J-20”落到同一个键上。

    7B 在需求与平台名里对连字符的处理很不稳定（`j20`、`j-20`、`J_20` 混用），
    逐个写别名会把表撑爆，统一归一化更省事。
    """
    lowered = text.lower()
    for char in (" ", "_", "-", "/", "\\"):
        lowered = lowered.replace(char, "")
    return lowered


def model_by_name(name: str) -> PlatformModel | None:
    """按平台名里的机型片段猜机型，例如 `blue_f35a_1` → F-35A。

    同一名字命中多个别名时取最长的一条：`j10c` 同时命中 `j10` 与 `j10c`，
    取长的才不会把歼-10C 认成歼-10。
    """
    normalized = _normalize(name)
    best: tuple[int, PlatformModel] | None = None
    for model in MODELS:
        for alias in model.aliases:
            key = _normalize(alias)
            if key and key in normalized:
                if best is None or len(key) > best[0]:
                    best = (len(key), model)
    return best[1] if best else None


def model_mentioned(requirement: str, model: PlatformModel) -> bool:
    """需求是否点名了这个机型（中英文写法都算）。"""
    normalized = _normalize(requirement)
    return any(_normalize(alias) in normalized for alias in model.aliases)


def catalog_text() -> str:
    """给 prompt 用的机型清单，一行一个机型，带上判读数值要用到的量。"""
    lines = []
    for model in MODELS:
        parts = [f"- {model.key}（{model.label}）：role {model.role}"]
        if model.radar_rcs_m2 is not None:
            parts.append(f"迎头 RCS {model.radar_rcs_m2:g} m2")
        if model.radar_range_km is not None:
            parts.append(f"对 1 m2 目标探测 {model.radar_range_km:g} km")
        if model.alt_m:
            parts.append(f"高度 {model.alt_m[0]:g}-{model.alt_m[1]:g} m")
        if model.speed_kts:
            parts.append(f"速度 {model.speed_kts[0]:g}-{model.speed_kts[1]:g} kt")
        if model.equipment:
            parts.append("固有 " + "/".join(model.equipment))
        lines.append("，".join(parts))
    return "\n".join(lines)
