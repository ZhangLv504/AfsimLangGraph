"""导弹末端精度探针：在受控场景里量“到底能靠多近”。

回归里的交战是多目标、多轮、双方互射，脱靶时分不清是制导、能量还是目标
选择的问题。这里把变量压到最小：一个巡逻射手、只带 1 发弹、对方**无武装**
直飞，然后在导弹上挂 0.01 s 的位置采样，输出最近接近距离（PCA）。

场景直接用 `render.render()` 生成，所以量到的是模板的真实产物；唯一的侵入
是在导弹 `platform_type` 里插一段追踪脚本。升级 AFSIM、改导弹参数或改交战
脚本之后，先跑一次这个探针，比翻回归报告快得多：

    python -m afsim_lg.cli probe-missile
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from afsim_lg.afsim.evt import parse_evt
from afsim_lg.afsim.runner import run_mission
from afsim_lg.config import get_settings
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

# 采样周期。导弹末端相对速度约 900 m/s，0.01 s 对应 9 m，刚好能分辨“命中”
# 与“差几十米”，再细下去收益不大而采样开销线性上升。
SAMPLE_INTERVAL_SEC = 0.01

# 探针的目标与射手几何：目标从北 40 km 处朝南直飞，射手在原点附近闭环巡逻。
# 沿用这条航路是因为回归里的脱靶就发生在“巡逻射手 + 迎面目标”这个几何上。
TARGET_START_LAT = 30.36
TARGET_END_LAT = 29.60
BASE_LAT = 30.0
BASE_LON = 120.0
ALT_M = 8000.0
SPEED_KTS = 420.0
DURATION_SEC = 240.0
FIRE_RANGE_KM = 40.0

# 挂在导弹 platform_type 内的追踪脚本：每 SAMPLE_INTERVAL_SEC 步记录一次对
# 敌方平台的最近距离与自身速度，平台销毁（命中或自毁）时写出结果。
TRACKER_BLOCK = f"""
   script_variables
      double mMinR = 1.0e12;
      double mMinT = -1.0;
      string mMinName = "";
      double mMaxV = 0.0;
   end_script_variables

   execute at_interval_of {SAMPLE_INTERVAL_SEC:g} sec
      double v = PLATFORM.Speed();
      if (v > mMaxV) {{ mMaxV = v; }}
      for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)
      {{
         WsfPlatform p = WsfSimulation.PlatformEntry(i);
         if (p.IsValid() && p.Side() != PLATFORM.Side())
         {{
            double r = PLATFORM.SlantRangeTo(p);
            if (r < mMinR) {{ mMinR = r; mMinT = TIME_NOW; mMinName = p.Name(); }}
         }}
      }}
   end_execute

   script void on_platform_deleted()
      writeln("PCA_RESULT ", PLATFORM.Name(), " ", mMinR, " ", mMinT, " ", mMaxV, " ", mMinName);
   end_script
"""

# writeln 空格分隔输出：PCA_RESULT <弹名> <最近距离 m> <时刻 s> <峰值速度 m/s> <目标名>
PCA_RE = re.compile(
    r"PCA_RESULT (\S+) ([0-9.eE+-]+) ([0-9.eE+-]+) ([0-9.eE+-]+) (\S*)"
)


@dataclass(frozen=True)
class PcaRecord:
    """一枚导弹的最近接近记录。"""

    missile: str
    min_range_m: float
    at_sec: float
    max_speed_mps: float
    target: str


def probe_laydown() -> Laydown:
    """受控场景的部署声明。

    射手是 5 点闭环巡逻，**首段朝北正对来袭目标**：交战脚本的离轴角在上线后
    改为按“目标方位相对机头”判定，射手会在第一个朝目标的航段上开火，探针必须
    复现这条迎头弹道，否则量的是一发近距离尾追弹（实测 PCA 489 m，会误判成
    制导退化）。目标无武装、直线南下，只保留“拦截一个匀速直飞目标”这一件事。

    Returns:
        可直接交给 `render()` 的部署态。
    """
    return Laydown(
        scenario="导弹末端精度探针：单发拦截直飞目标",
        duration_sec=DURATION_SEC,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                domain="air",
                equipment=["radar", "aam"],
                # 只带 1 发：多轮交战会把“这一发打得准不准”和装填节奏混在一起
                weapon_quantity=1,
                magazine_depth=1,
                weapon_range_km=FIRE_RANGE_KM,
                # 先北后东的闭环：首段机头正对北方 40 km 处的目标
                route=[
                    Waypoint(lat=BASE_LAT, lon=BASE_LON, alt_m=ALT_M, speed_kts=SPEED_KTS),
                    Waypoint(lat=BASE_LAT + 0.18, lon=BASE_LON, alt_m=ALT_M),
                    Waypoint(lat=BASE_LAT + 0.18, lon=BASE_LON + 0.18, alt_m=ALT_M),
                    Waypoint(lat=BASE_LAT, lon=BASE_LON + 0.18, alt_m=ALT_M),
                    Waypoint(lat=BASE_LAT, lon=BASE_LON, alt_m=ALT_M),
                ],
            ),
            PlatformSpec(
                name="blue_target",
                side="blue",
                role="fighter",
                domain="air",
                # 只有雷达、没有火力：排除“对方也射导弹”带来的目标选择干扰
                equipment=["radar"],
                route=[
                    Waypoint(lat=TARGET_START_LAT, lon=BASE_LON, alt_m=ALT_M, speed_kts=SPEED_KTS),
                    Waypoint(lat=TARGET_END_LAT, lon=BASE_LON, alt_m=ALT_M, speed_kts=SPEED_KTS),
                ],
            ),
        ],
    )


def inject_tracker(text: str) -> str:
    """把追踪脚本插进导弹 `platform_type`。

    导弹类型在全局区先定义，所以文件里第一个 `end_platform_type` 就是它；
    找不到说明渲染结构变了，直接抛错而不是静默产出一份没有采样的工程。

    Args:
        text: `render()` 产出的 main.txt 内容。

    Returns:
        注入追踪脚本后的内容。
    """
    marker = "end_platform_type"
    index = text.find(marker)
    if index < 0 or "platform_type MISSILE" not in text[:index]:
        raise ValueError("main.txt 里找不到导弹 platform_type，探针无法注入追踪脚本")
    return text[:index] + TRACKER_BLOCK + text[index:]


def probe_scenario() -> str:
    """生成探针工程文本。

    Returns:
        注入追踪脚本后的 main.txt 内容。
    """
    files = render(probe_laydown())
    return inject_tracker(files["main.txt"])


def parse_pca(output: str) -> list[PcaRecord]:
    """从 mission 的 stdout 里抽出各弹的最近接近记录。

    Args:
        output: mission.exe 的完整输出。

    Returns:
        按出现顺序排列的记录；没有输出（弹没发射）时为空列表。
    """
    return [
        PcaRecord(
            missile=match.group(1),
            min_range_m=float(match.group(2)),
            at_sec=float(match.group(3)),
            max_speed_mps=float(match.group(4)),
            target=match.group(5),
        )
        for match in PCA_RE.finditer(output)
    ]


def run_probe(out_dir: Path | str | None = None, timeout_sec: float = 600) -> dict:
    """跑一次探针并汇总结果。

    Args:
        out_dir: 产物目录；None 时写到 `workspace/probes/missile-<时间戳>`。
        timeout_sec: mission.exe 超时秒数。

    Returns:
        含发射/命中/毁伤计数、PCA 明细与产物路径的字典。
    """
    settings = get_settings()
    if out_dir is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        work = settings.project_root / "workspace" / "probes" / f"missile-{stamp}"
    else:
        work = Path(out_dir)
        if not work.is_absolute():
            work = settings.project_root / work
    (work / "output").mkdir(parents=True, exist_ok=True)
    (work / "main.txt").write_text(probe_scenario(), encoding="utf-8")

    result = run_mission(work, timeout_sec=timeout_sec, settings=settings)
    (work / "mission_stdout.log").write_text(result.output, encoding="utf-8")
    pca = parse_pca(result.output)

    evt_path = work / "output" / "events.evt"
    # EvtSummary 里这三个字段是明细列表，计数要自己取长度
    summary = parse_evt(evt_path) if evt_path.is_file() else None
    fires = len(summary.fires) if summary else 0
    hits = len(summary.hits) if summary else 0
    kills = len(summary.kills) if summary else 0
    return {
        "ok": result.ok,
        "workdir": str(work),
        "elapsed_sec": round(result.elapsed_sec, 1),
        "fires": fires,
        "hits": hits,
        "kills": kills,
        "hit": hits > 0,
        "pca": [asdict(record) for record in pca],
        "errors": result.errors[:5],
    }


def main(argv: list[str] | None = None) -> int:
    """命令行入口：默认输出 JSON，失败或未命中时返回非零。"""
    import argparse

    parser = argparse.ArgumentParser(description="受控场景下量导弹末端精度（PCA）")
    parser.add_argument("--out", help="产物目录，相对路径按项目根解析")
    parser.add_argument("--timeout", type=float, default=600.0, help="mission.exe 超时秒数")
    args = parser.parse_args(argv)

    report = run_probe(args.out, args.timeout)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["ok"] and report["hit"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
