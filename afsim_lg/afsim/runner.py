"""mission.exe 子进程适配层。

AFSIM 的输出路径相对进程 cwd，因此运行前始终把工作目录切换到工程目录，否则
`event_output` 等文件会写到调用方的目录或直接失败。
"""

import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from afsim_lg.config import Settings, get_settings


@dataclass
class MissionResult:
    """一次 mission.exe 执行的结果摘要。"""

    ok: bool
    exit_code: int
    workdir: Path
    input_file: str
    elapsed_sec: float
    errors: list[str] = field(default_factory=list)
    output: str = ""
    timed_out: bool = False
    # 仿真结束时刻（秒），来自 mission.log 的 `complete <t>`。引擎没启动时为
    # None：调用方必须把 None 当成「无证据」，不能当成「跑完了」。
    sim_end_sec: float | None = None
    # 不带 file:line 位置的错误：属运行环境问题，不能拿去改想定
    environment_errors: list[str] = field(default_factory=list)


def extract_errors(output: str) -> list[str]:
    """提取 ERROR/FATAL 行，并把下一行的位置信息并入同一条错误。

    AFSIM 把错误位置单独放在下一行（如 `'main.txt', line 10`），拆开会让
    修复提示词失去定位信息。

    Args:
        output: mission.exe 的完整标准输出与标准错误。

    Returns:
        去重前的错误消息列表。
    """
    errors: list[str] = []
    lines = output.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith(("***** ERROR", "***** FATAL")):
            continue
        message = stripped.lstrip("* ").strip()
        # 位置信息单独打印在错误行的下一行，并入同一条便于模型定位
        location = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if location.startswith("'"):
            message = f"{message} @ {location}"
        errors.append(message)
    return errors


def extract_link_warnings(output: str) -> list[str]:
    """提取构件链接类告警。

    `Platform part unable to link` 表示某个 sensor/comm 的 `internal_link`
    指向了不存在的处理器：工程能跑、退出码也是 0，但那条链路是断的，
    检测或上报会静默失效。它属于渲染缺陷，必须让部署态判失败，不能只当
    日志噪声。

    Args:
        output: mission.exe 的完整标准输出与标准错误。

    Returns:
        去重后的链接告警列表；没有时为空。
    """
    markers = ("Platform part unable to link",)
    seen: list[str] = []
    for line in output.splitlines():
        stripped = line.strip()
        if any(marker in stripped for marker in markers):
            message = stripped.lstrip("* ").strip()
            if message not in seen:
                seen.append(message)
    return seen


# mission.log 的结束行：`2026-11-29 11:32:58 complete 120.001 0.004 0.000`
SIM_COMPLETE_RE = re.compile(r"\bcomplete\s+([\d.]+)")


def split_environment_errors(errors: list[str]) -> list[str]:
    """挑出不带位置信息的错误。

    AFSIM 对想定缺陷一定给出 `'文件', line N`；只有「打不开系统日志」
    「event_pipe 写不进去」这类运行环境问题才没有位置。把它们混进修复
    提示词，模型会去改本来正确的想定。

    Args:
        errors: `extract_errors` 的结果。

    Returns:
        不带位置信息的错误子集；没有时为空列表。
    """
    return [item for item in errors if "@ '" not in item]


def read_sim_end(workdir: Path | str) -> float | None:
    """读 mission.log 得到仿真结束时刻。

    mission.log 由 AFSIM 自己写在工程目录，同一目录重复运行会追加记录，
    所以只取最后一条。读不到（静态检查阶段就失败、引擎没启动）返回 None，
    调用方必须把 None 当成「无证据」。

    Args:
        workdir: 工程目录。

    Returns:
        仿真结束秒数；无记录时为 None。
    """
    log = Path(workdir) / "mission.log"
    if not log.is_file():
        return None
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = SIM_COMPLETE_RE.findall(text)
    if not matches:
        return None
    try:
        return float(matches[-1])
    except ValueError:
        return None


def run_mission(
    workdir: Path | str,
    input_file: str = "main.txt",
    timeout_sec: float = 600,
    settings: Settings | None = None,
) -> MissionResult:
    """在指定工程目录运行 mission.exe。

    Args:
        workdir: 工程目录，子进程的 cwd。
        input_file: 入口文件名，相对 workdir。
        timeout_sec: 超时秒数。
        settings: 可注入的配置，测试时使用。

    Returns:
        包含通过状态、退出码、错误列表与完整输出的结果。

    Raises:
        FileNotFoundError: mission.exe 或入口文件不存在。
    """
    settings = settings or get_settings()
    workdir = Path(workdir).resolve()
    if not settings.mission_exe.is_file():
        raise FileNotFoundError(f"mission.exe not found: {settings.mission_exe}")
    if not (workdir / input_file).is_file():
        raise FileNotFoundError(f"input file not found: {workdir / input_file}")

    started = time.monotonic()
    try:
        proc = subprocess.run(
            # -es 是默认的事件步进执行器，显式写出避免依赖版本默认值
            [str(settings.mission_exe), "-es", input_file],
            cwd=workdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            # AFSIM 的 Qt 组件偶尔输出非 UTF-8 字节，替换而不是整段丢弃
            errors="replace",
            timeout=timeout_sec,
        )
        elapsed = time.monotonic() - started
        output = proc.stdout + proc.stderr
        errors = extract_errors(output)
        # 退出码之外再用 FATAL 兜底，避免日志已报致命错误却被判成功
        ok = proc.returncode == 0 and not any("FATAL" in e for e in errors)
        return MissionResult(
            ok=ok,
            exit_code=proc.returncode,
            workdir=workdir,
            input_file=input_file,
            elapsed_sec=elapsed,
            errors=errors,
            output=output,
            sim_end_sec=read_sim_end(workdir),
            environment_errors=split_environment_errors(errors),
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        output = (exc.stdout or "") + (exc.stderr or "")
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        return MissionResult(
            ok=False,
            # 超时没有真实退出码，用 -1 标记，调用方据此区分“跑挂”和“超时”
            exit_code=-1,
            workdir=workdir,
            input_file=input_file,
            elapsed_sec=elapsed,
            errors=[f"timeout after {timeout_sec}s"],
            output=output,
            timed_out=True,
        )


def check_env(settings: Settings | None = None) -> dict:
    """检查 AFSIM 安装并读取版本号。

    Args:
        settings: 可注入的配置，测试时使用。

    Returns:
        包含 afsim_home、mission_exe、是否存在与版本的字典。
    """
    settings = settings or get_settings()
    info = {
        "afsim_home": str(settings.afsim_home),
        "mission_exe": str(settings.mission_exe),
        "exists": settings.mission_exe.is_file(),
        "version": None,
    }
    if info["exists"]:
        proc = subprocess.run(
            [str(settings.mission_exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        info["version"] = proc.stdout.strip().splitlines()[1].strip()
    return info
