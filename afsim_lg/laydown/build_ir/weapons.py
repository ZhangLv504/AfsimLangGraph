"""AFSIM IR 构建：weapons。"""

from __future__ import annotations

from afsim_lg.laydown.build_ir.common import DEFAULT_ARTILLERY_FIRE_GAP_SEC, DEFAULT_FIRE_GAP_SEC, DEFAULT_RELOAD_SEC, FIRE_OFF_BORESIGHT_DEG, FireTable, MISSILE_LAUNCH_ENVELOPE_KM, MISSILE_WEAPON


def _artillery_weapon_block(table: FireTable) -> list[str]:
    """炮位上的间瞄武器：弹量在武器类型里，这里只挂一个实例。"""
    return [f"   weapon arty {table.key}", "   end_weapon"]

def _artillery_block(
    table: FireTable, range_km: float, salvo: int = 1
) -> list[str]:
    """间瞄射击脚本：找射程带内最近的敌方平台，按坐标解算并齐射。

    与直瞄脚本的三点差别：
    - 只给**坐标**（`SetLocation`），不给目标航迹。间瞄由火力计算机解算弹道，
      不需要弹上导引；官方 `WARLOCK_FireAtLocation` 就是这个写法。
    - 有**最小射程**：射表的下界之外打不到（152mm 仰角打不到 10 km 内）。
    - 发射失败要等更久：解算不出来时 30 s 后再试，避免每帧刷请求。

    Args:
        table: 选中的射表。
        range_km: 需求给的交战距离；超过表上限时按表上限。
        salvo: 一次齐射几发；管式炮 1 发，火箭炮 4 发（单发杀伤概率只有 0.5）。

    Returns:
        渲染出的 processor 块行。
    """
    max_range_m = min(range_km, table.max_km) * 1000.0
    min_range_m = table.min_km * 1000.0
    return [
        "   processor fire_ctrl WSF_SCRIPT_PROCESSOR",
        "      script_variables",
        f"         double MIN_RANGE = {min_range_m:.1f};",
        f"         double MAX_RANGE = {max_range_m:.1f};",
        f"         double FIRE_GAP = {DEFAULT_ARTILLERY_FIRE_GAP_SEC:g};",
        f"         double next_shot = {DEFAULT_ARTILLERY_FIRE_GAP_SEC:g};",
        "      end_script_variables",
        "      update_interval 2 sec",
        "      on_update",
        "         if (TIME_NOW >= next_shot)",
        "         {",
        "            int best = -1;",
        "            double best_range = MAX_RANGE;",
        "            for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)",
        "            {",
        "               WsfPlatform tgt = WsfSimulation.PlatformEntry(i);",
        # 弹丸同样带 category WEAPON，不跳过会朝在飞的炮弹开火
        "               if (tgt.IsValid() && tgt.Side() != PLATFORM.Side()"
        ' && !tgt.CategoryMemberOf("WEAPON"))',
        "               {",
        "                  double r = PLATFORM.SlantRangeTo(tgt);",
        "                  if (r >= MIN_RANGE && r <= best_range)",
        "                  {",
        "                     best_range = r;",
        "                     best = i;",
        "                  }",
        "               }",
        "            }",
        "            if (best >= 0)",
        "            {",
        "               WsfPlatform tgt = WsfSimulation.PlatformEntry(best);",
        # 间瞄只需要一个目标点：SetLocationLLA 直接把经纬度写进航迹，
        # 不用先构造 WsfGeoPoint（2.9 的 WsfGeoPoint 没有 SetLatLonAlt）
        "               WsfTrack trk = WsfTrack();",
        "               trk.SetLocationLLA(tgt.Latitude(), tgt.Longitude(), 0.0);",
        "               trk.Initialize();",
        f"               if (PLATFORM.WeaponEntry(0).FireSalvo(trk, {salvo}))",
        "               {",
        "                  next_shot = TIME_NOW + FIRE_GAP;",
        "               }",
        "               else",
        "               {",
        "                  next_shot = TIME_NOW + 30.0;",
        "               }",
        "            }",
        "         }",
        "      end_on_update",
        "   end_processor",
    ]

def _weapon_block(
    item: str,
    quantity: int,
    depth: int,
    increment: int | None = None,
    *,
    cooperative: bool = False,
    seeker_key: str = "",
) -> list[str]:
    """挂载火力武器，并把总弹量分成“挂架 + 多轮装填”。

    需求里的“N 枚”是**总弹量**：一次挂 `depth` 枚，剩下的进备弹库。
    打空后引擎按 `reload_time` 补 `increment` 枚，库里有就继续补——于是
    弹量大于挂架深度时会出现多轮交战。`increment` 比 `depth` 大就是
    “打 2 装 3”：挂架打空后一次补 3 枚，下一轮能连打 3 发。

    Args:
        item: `aam` / `sam` / `gun`。
        quantity: 总弹量，来自需求里的“N 枚”。
        depth: 挂架深度（首轮挂几枚）。
        increment: 每次装填枚数；None 表示与挂架深度相同。

    Returns:
        渲染出的 weapon 块行。
    """
    loaded = min(quantity, depth)
    reserve = quantity - loaded
    name = "COOP_AAM" if cooperative else MISSILE_WEAPON[item]
    if seeker_key and not cooperative:
        name = f"{name}_{seeker_key}"
    lines = [
        f"   weapon {item} {name}",
        f"      quantity {loaded}",
    ]
    if reserve > 0:
        lines += [
            f"      reload_inventory {reserve}",
            f"      reload_increment {increment or depth}",
            # 阈值 0：打空才装填；装填期间不再接受发射请求，避免空转刷事件
            "      reload_threshold 0",
            f"      reload_time {DEFAULT_RELOAD_SEC:g} sec",
            "      inhibit_while_reloading true",
        ]
    lines.append("   end_weapon")
    return lines

def _shooter_block(
    item: str,
    range_m: float,
    envelope_km: float = MISSILE_LAUNCH_ENVELOPE_KM,
    omni: bool = False,
    emitter_only: bool = False,
    fire_gap_sec: float = DEFAULT_FIRE_GAP_SEC,
) -> list[str]:
    """自动交战脚本：每隔几秒找发射包线内最近的敌方平台开一炮。

    两个圈不是一回事：`MAX_RANGE` 是需求给的**验收口径**（“射程 80 公里”），
    `FIRE_RANGE` 是模板导弹真正能打到的距离（约 40 km）。在 60 km 外开火
    只会得到一串注定脱靶的弹，所以实际发射门限取两者的小值，等目标进入
    包线再打。

    遍历平台而不写死目标名，因为部署态里目标名由模型决定。射程外不发射，
    避免部署距离很远时打一堆注定脱靶的弹。每次只打最近的一架，打空后
    等装填，所以弹量大于 1 时能看到连续多波次交战而不是只开一枪。

    离轴角用 `RelativeBearingTo`（目标方位相对本机航向），不是
    `HeadingDifferenceOf`（两机航向之差）：迎头交战时后者恒为 180°，45° 门限
    会把迎头构型全部挡掉。静止平台（地面/水面阵地）速度约 0，发射架可全向
    转动，门限放宽到 180°。

    Args:
        item: 武器实例名。
        range_m: 需求给的交战门限（米）。
        envelope_km: 模板武器真正能打到的距离；与 `range_m` 取小值作为发射门限。
        omni: 是否忽略离轴门限。坦克炮塔可全向转动，车辆即使 30 kt 行进中
            也应该允许侧向开火，不能套飞机的机头朝向约束。
        emitter_only: 只对开着传感器的平台开火（反辐射导弹用）。传感器全关的
            目标不发射，避免把“打辐射源”退化成“打任何目标”。
        fire_gap_sec: 相邻两次发射的间隔；高炮 1 s、反坦克导弹 5 s，
            其余弹种沿用 3 s。

    Returns:
        渲染出的 processor 块行。
    """
    fire_range_m = min(range_m, envelope_km * 1000.0)
    return [
        "   processor shooter WSF_SCRIPT_PROCESSOR",
        "      script_variables",
        f"         double MAX_RANGE = {range_m:g};",
        f"         double FIRE_RANGE = {fire_range_m:g};",
        # 离轴角太大时导弹要先掉头，末段能量不够；实战也是大致对准才发射
        f"         double OFF_BORESIGHT = {FIRE_OFF_BORESIGHT_DEG:g};",
        f"         bool OMNI = {'true' if omni else 'false'};",
        f"         bool EMITTER_ONLY = {'true' if emitter_only else 'false'};",
        f"         double FIRE_GAP = {fire_gap_sec:g};",
        f"         double RELOAD_WAIT = {DEFAULT_RELOAD_SEC:g};",
        f"         double next_shot = {fire_gap_sec:g};",
        "      end_script_variables",
        "      update_interval 1 sec",
        "      on_update",
        "         if (TIME_NOW >= next_shot)",
        "         {",
        f'            WsfWeapon wpn = PLATFORM.Weapon("{item}");',
        "            if (wpn.IsValid())",
        "            {",
        "               int best = -1;",
        "               double best_range = FIRE_RANGE;",
        "               for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)",
        "               {",
        "                  WsfPlatform tgt = WsfSimulation.PlatformEntry(i);",
        # 弹丸也是敌方平台且往往更近：不排除就会看到“拿炮弹打炮弹”，
        # 命中数虚低（实测 4v2 场景 12 发里 9 发朝对方弹丸开火）
        "                  if (tgt.IsValid() && tgt.Side() != PLATFORM.Side()"
        ' && !tgt.CategoryMemberOf("WEAPON"))',
        "                  {",
        "                     bool usable = true;",
        "                     if (EMITTER_ONLY)",
        "                     {",
        "                        bool emits = false;",
        "                        for (int s = 0; s < tgt.SensorCount(); s = s + 1)",
        "                        {",
        "                           if (tgt.SensorEntry(s).IsTurnedOn()) emits = true;",
        "                        }",
        "                        usable = emits;",
        "                     }",
        "                     double r = PLATFORM.SlantRangeTo(tgt);",
        # 离轴角 = 目标方位相对本机航向的夹角。不能用 HeadingDifferenceOf：
        # 它是“两机航向之差”（官方示例把它打在 Header/Target 之间），迎头交战
        # 恒为 180°，45° 门限会把所有迎头构型全部挡掉——实测同一场景把门限
        # 放宽到 90° 才出现发射，正是这个语义错位的表现。
        "                     double off = PLATFORM.RelativeBearingTo(tgt);",
        "                     if (off > 180.0) off = off - 360.0;",
        "                     if (off < -180.0) off = off + 360.0;",
        # 地面/水面阵地是静止的，发射架可全向转动；炮塔平台（omni）行进中
        # 也能侧向开火，两者都不受机头朝向约束
        "                     double limit = OFF_BORESIGHT;",
        "                     if (OMNI || PLATFORM.Speed() < 1.0) limit = 180.0;",
        "                     if (usable && r <= best_range && off <= limit && off >= -limit)",
        "                     {",
        "                        best_range = r;",
        "                        best = i;",
        "                     }",
        "                  }",
        "               }",
        "               if (best >= 0)",
        "               {",
        "                  WsfPlatform tgt = WsfSimulation.PlatformEntry(best);",
        "                  WsfTrack trk = tgt.MakeTrack();",
        "                  wpn.CueToTarget(trk);",
        "                  if (wpn.Fire(trk))",
        "                  {",
        "                     next_shot = TIME_NOW + FIRE_GAP;",
        "                  }",
        "                  else",
        "                  {",
        "                     next_shot = TIME_NOW + RELOAD_WAIT;",
        "                  }",
        "               }",
        "            }",
        "         }",
        "      end_on_update",
        "   end_processor",
    ]
