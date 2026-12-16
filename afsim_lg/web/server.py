"""`afsim-lg-web` 启动入口：解析参数并以工厂模式拉起 uvicorn。

开发期前端跑 Vite（`npm run dev`，代理 `/api`）；交付期 `web/dist/` 存在时由
FastAPI 直接静态托管，单进程即可对外服务。

S2-2 在启动入口补齐冷启动自检：复用 S2-1 的只读环境诊断（`env_check`）与数据库
诊断（`db.engine.diagnose_database`），并追加目标 host/port 占用探测；`--check`
只做自检并输出中文结果，正常启动前打印轻量摘要（可用 `--skip-check` 跳过），
端口被占用时给出中文提示与替代端口建议，不抛长 traceback。
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
from collections.abc import Callable

from afsim_lg.application.env_check import (
    DEFAULT_OLLAMA_TIMEOUT_SEC,
    EnvCheckItem,
    EnvCheckReport,
    append_env_check,
    collect_env_report,
    format_env_report,
    redact_url_credentials,
)
from afsim_lg.config import Settings, get_settings

# 端口被占用时向前探测的空闲端口候选数量
PORT_SUGGEST_ATTEMPTS = 20
# `--open` 等待服务开始监听的默认上限（秒）与轮询间隔
OPEN_READY_TIMEOUT_SEC = 15.0
OPEN_READY_INTERVAL_SEC = 0.1

# 可注入的启动/打开浏览器/就绪等待实现
ServerRunner = Callable[..., None]
BrowserOpener = Callable[[str], bool]
ReadyWaiter = Callable[[str, int, threading.Event], bool]


# --------------------------------------------------------------------------- #
# 目标端口占用探测
# --------------------------------------------------------------------------- #
def _connect_host(host: str) -> str:
    """把监听地址换算成适合客户端连接/浏览器打开的地址。"""
    value = (host or "").strip()
    if value in {"", "0.0.0.0"}:
        return "127.0.0.1"
    if value in {"::", "[::]"}:
        return "::1"
    if value.startswith("[") and value.endswith("]"):
        return value[1:-1]
    return value


def format_server_url(host: str, port: int) -> str:
    """生成浏览器可访问的本机地址（通配地址折算为回环地址）。"""
    target = _connect_host(host)
    if ":" in target and not target.startswith("["):
        target = f"[{target}]"
    return f"http://{target}:{port}/"


def probe_port_available(
    host: str, port: int, *, timeout: float = 0.3
) -> tuple[bool, str]:
    """探测目标 host/port 是否可用，返回 (是否可用, 说明)。

    先尝试连接（已有服务在监听即可快速判定），连接失败再做一次独占绑定探测
    （捕获「已绑定但未监听」或系统保留端口等占用）。Windows 上不使用
    `SO_REUSEADDR`（会允许复用已被占用的端口造成误判），改用独占绑定。
    """
    if port <= 0 or port > 65535:
        return False, f"端口号 {port} 超出有效范围（1-65535）"
    connect_target = _connect_host(host)
    try:
        with socket.create_connection((connect_target, port), timeout=timeout):
            return False, f"{connect_target}:{port} 已有服务在监听"
    except OSError:
        pass

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    # 兼容 `[::1]` 形式：socket.bind 需要不带方括号的地址
    bind_host = (host or "127.0.0.1").strip("[]")
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((bind_host, port))
    except OSError as exc:
        return False, f"{bind_host}:{port} 无法绑定（{type(exc).__name__}: {exc}）"
    return True, f"{bind_host}:{port} 可用"


def suggest_free_port(
    host: str,
    port: int,
    *,
    attempts: int = PORT_SUGGEST_ATTEMPTS,
    probe: Callable[[str, int], tuple[bool, str]] | None = None,
) -> int | None:
    """从 `port + 1` 起向后寻找一个可用端口；找不到返回 None。"""
    checker = probe or probe_port_available
    for offset in range(1, attempts + 1):
        candidate = port + offset
        if candidate > 65535:
            break
        ok, _ = checker(host, candidate)
        if ok:
            return candidate
    return None


def _port_check_item(
    host: str,
    port: int,
    ok: bool,
    detail: str,
    *,
    probe: Callable[[str, int], tuple[bool, str]] | None = None,
) -> EnvCheckItem:
    """根据已知端口探测结果构造检查项（占用时附带替代端口建议）。"""
    if ok:
        return EnvCheckItem(
            key="port",
            label="服务端口",
            status="ok",
            summary=f"{host}:{port} 可用",
            detail=detail,
            data={"host": host, "port": port, "available": True},
        )
    suggested = suggest_free_port(host, port, probe=probe)
    if suggested is not None:
        advice = (
            f"关闭占用 {port} 端口的程序，或改用其他端口："
            f"--port {suggested}（start-web.ps1 -Port {suggested}）"
        )
    else:
        advice = "关闭占用该端口的程序，或改用其他未被占用的端口（--port <端口>）"
    return EnvCheckItem(
        key="port",
        label="服务端口",
        status="fail",
        summary=f"端口 {port} 已被占用或无法绑定",
        detail=detail,
        advice=advice,
        data={
            "host": host,
            "port": port,
            "available": False,
            "suggested_port": suggested,
        },
    )


def build_port_check_item(
    host: str,
    port: int,
    *,
    probe: Callable[[str, int], tuple[bool, str]] | None = None,
) -> EnvCheckItem:
    """探测目标 host/port 并转为与 S2-1 诊断对齐的检查项。"""
    checker = probe or probe_port_available
    ok, detail = checker(host, port)
    return _port_check_item(host, port, ok, detail, probe=checker)


# --------------------------------------------------------------------------- #
# 启动前自检（复用 S2-1 诊断）
# --------------------------------------------------------------------------- #
def _database_item(settings: Settings) -> dict:
    """入口层数据库诊断项：复用 `db.engine.diagnose_database`，异常兜底不崩溃。"""
    from afsim_lg.config import db_url

    try:
        from afsim_lg.db.engine import configured_url, diagnose_database
    except ImportError:
        return {
            "key": "database",
            "label": "数据库",
            "status": "warn",
            "summary": "未安装数据库依赖（可选）",
            "detail": "缺少 sqlalchemy / pymysql，仅影响方案历史、文档与三维回放",
            "advice": '需要工作台历史/文档时执行 pip install -e ".[web]"',
            "data": {"configured": False, "checked": False},
        }
    try:
        return diagnose_database(configured_url(db_url(settings)))
    except Exception as exc:  # noqa: BLE001 - 诊断入口不因未配库/断库崩溃
        return {
            "key": "database",
            "label": "数据库",
            "status": "fail",
            "summary": "数据库检查异常",
            "detail": redact_url_credentials(f"{type(exc).__name__}: {exc}"),
            "advice": "检查 AFSIM_DB_URL / code/db-config.json 与数据库驱动安装",
            "data": {"configured": True, "checked": False},
        }


def collect_startup_report(
    host: str,
    port: int,
    *,
    settings: Settings | None = None,
    ollama_timeout: float = DEFAULT_OLLAMA_TIMEOUT_SEC,
    port_probe: Callable[[str, int], tuple[bool, str]] | None = None,
    port_result: tuple[bool, str] | None = None,
) -> EnvCheckReport:
    """执行启动前完整自检：S2-1 七项检查 + 目标端口占用探测。

    Args:
        host: 监听地址。
        port: 监听端口。
        settings: 可注入配置；None 使用进程配置。
        ollama_timeout: Ollama 探测超时（秒）。
        port_probe: 可注入端口探测函数（测试用）。
        port_result: 已知端口探测结果（正常启动时避免重复探测）。

    Returns:
        在 S2-1 报告基础上追加 `port` 检查项并重算整体状态与摘要的报告。
    """
    current = settings or get_settings()
    database = _database_item(current)
    report = collect_env_report(
        current, database=database, ollama_timeout=ollama_timeout
    )
    checker = port_probe or probe_port_available
    if port_result is None:
        ok, detail = checker(host, port)
    else:
        ok, detail = port_result
    item = _port_check_item(host, port, ok, detail, probe=checker)
    return append_env_check(report, item)


def format_startup_summary(report: EnvCheckReport) -> str:
    """正常启动前的轻量自检摘要：一行总体结论 + 非 ok 项摘要与建议。"""
    labels = {"ok": "通过", "warn": "提醒", "fail": "失败"}
    lines = [
        f"启动前自检：{labels[report.status]}（{report.status.upper()}）"
        f"—— {report.summary}"
    ]
    for item in report.checks:
        if item.status == "ok":
            continue
        line = f"  [{item.status.upper()}] {item.label}：{item.summary}"
        if item.advice:
            line += f"；建议：{item.advice}"
        lines.append(line)
    if report.status == "fail":
        lines.append("  注意：存在失败项，服务仍会启动，但相关功能可能不可用。")
    if report.status != "ok":
        lines.append(
            "  提示：运行 --check 查看完整自检结果，或用 --skip-check 跳过本摘要。"
        )
    return "\n".join(lines)


def format_port_conflict(host: str, port: int, detail: str) -> str:
    """端口被占用时的中文提示与替代端口建议（不输出 traceback）。"""
    suggested = suggest_free_port(host, port)
    lines = [
        f"启动失败：目标端口 {host}:{port} 已被占用或无法绑定（{detail}）。",
        "处理建议：",
        "  1. 关闭占用该端口的程序（例如上次未退出的工作台进程）；",
    ]
    if suggested is not None:
        lines.append(
            f"  2. 或改用其他端口启动："
            f"python -m afsim_lg.web.server --port {suggested}"
            f"（start-web.ps1 -Port {suggested}）；"
        )
    else:
        lines.append(
            "  2. 或改用其他未被占用的端口启动："
            "python -m afsim_lg.web.server --port <端口>；"
        )
    lines.append(f"  3. 先只做启动前自检：python -m afsim_lg.web.server --check。")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 默认启动器与浏览器打开（可被 main 参数替换）
# --------------------------------------------------------------------------- #
def _default_run_server(*, host: str, port: int, reload: bool) -> None:
    """用 uvicorn 以工厂模式拉起 FastAPI 应用。"""
    import uvicorn

    uvicorn.run(
        "afsim_lg.web.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
    )


def _default_open_browser(url: str) -> bool:
    """用系统默认浏览器打开地址；失败返回 False 不阻塞服务。"""
    try:
        import webbrowser

        return bool(webbrowser.open(url))
    except Exception:  # noqa: BLE001 - 打开浏览器失败不影响服务启动
        return False


def wait_for_server_ready(
    host: str,
    port: int,
    stop_event: threading.Event,
    *,
    timeout: float = OPEN_READY_TIMEOUT_SEC,
    interval: float = OPEN_READY_INTERVAL_SEC,
    connect_timeout: float = 0.2,
) -> bool:
    """轮询端口直到开始监听或超时/收到停止信号。

    默认每 0.2 秒尝试一次 TCP 连接，最多等待约 15 秒；`run()` 结束或启动失败时
    由调用方设置 `stop_event`，此函数尽快返回 False，避免打开死链浏览器标签页。
    """
    target = _connect_host(host)
    deadline = time.monotonic() + timeout
    while not stop_event.is_set():
        try:
            with socket.create_connection((target, port), timeout=connect_timeout):
                return True
        except OSError:
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        stop_event.wait(min(interval, remaining))
    return False


def _refresh_settings_cache() -> None:
    """清空配置单例缓存，使本次写入的环境变量在同一进程内立即生效。"""
    clear = getattr(get_settings, "cache_clear", None)
    if callable(clear):
        clear()


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def main(
    argv: list[str] | None = None,
    *,
    runner: ServerRunner | None = None,
    browser_opener: BrowserOpener | None = None,
    ready_waiter: ReadyWaiter | None = None,
) -> int:
    """启动 B/S 服务或执行启动前自检。

    Args:
        argv: 命令行参数；None 用 `sys.argv`。
        runner: 可注入的服务启动函数（测试用），默认 uvicorn。
        browser_opener: 可注入的浏览器打开函数（测试用），默认 webbrowser。
        ready_waiter: 可注入的服务就绪等待函数 `(host, port, stop_event) -> bool`，
            默认轮询端口连通（约 15 秒超时）。

    Returns:
        进程退出码：正常退出/纯 warn 自检返回 0；阻塞失败返回非 0。
    """
    parser = argparse.ArgumentParser(
        prog="afsim-lg-web", description="AfsimLangGraph B/S 工作台后端"
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=8000, help="监听端口，默认 8000")
    parser.add_argument("--reload", action="store_true", help="开发期热重载")
    parser.add_argument("--db-url", help="覆盖数据库 DSN（写入 AFSIM_DB_URL）")
    parser.add_argument(
        "--max-workers",
        type=int,
        help="生成任务并发上限，默认 1（串行，保护本地推理与仿真）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="仅执行启动前自检（环境诊断 + 目标端口探测），输出中文结果后退出",
    )
    parser.add_argument(
        "--skip-check",
        action="store_true",
        help="跳过启动前的轻量自检摘要打印",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="启动并等待服务就绪后在默认浏览器打开本机工作台地址",
    )
    args = parser.parse_args(argv)

    if args.port <= 0 or args.port > 65535:
        print(
            f"参数错误：--port 必须在 1-65535 之间（当前值：{args.port}）",
            file=sys.stderr,
        )
        return 2
    if args.max_workers is not None and args.max_workers <= 0:
        print(
            f"参数错误：--max-workers 必须大于 0（当前值：{args.max_workers}）",
            file=sys.stderr,
        )
        return 2

    # 工厂模式下 uvicorn 无法传参，统一通过环境变量注入配置层；
    # 必须在自检之前注入并刷新清理配置单例缓存，使后续自检与运行时配置一致生效。
    env_injected = False
    if args.db_url:
        os.environ["AFSIM_DB_URL"] = args.db_url
        env_injected = True
    if args.max_workers is not None:
        os.environ["AFSIM_WEB_MAX_WORKERS"] = str(args.max_workers)
        env_injected = True
    if env_injected:
        _refresh_settings_cache()

    if args.check:
        report = collect_startup_report(args.host, args.port)
        print(format_env_report(report))
        return 1 if report.status == "fail" else 0

    port_ok, port_detail = probe_port_available(args.host, args.port)
    if not port_ok:
        print(format_port_conflict(args.host, args.port, port_detail), file=sys.stderr)
        return 1

    if not args.skip_check:
        report = collect_startup_report(
            args.host, args.port, port_result=(port_ok, port_detail)
        )
        print(format_startup_summary(report))

    url = format_server_url(args.host, args.port)
    print(f"B/S 工作台：{url}")

    stop_event = threading.Event()
    opener_thread: threading.Thread | None = None
    if args.open:
        opener = browser_opener or _default_open_browser
        waiter = ready_waiter or wait_for_server_ready

        def _open_when_ready() -> None:
            # 等到端口真正开始监听后再打开浏览器；run() 返回或启动失败时
            # stop_event 会被置位，绝不打开指向死链的标签页。
            if stop_event.is_set() or not waiter(args.host, args.port, stop_event):
                return
            if stop_event.is_set():
                return
            try:
                opened = opener(url)
            except Exception as exc:  # noqa: BLE001 - 打开浏览器失败不应中断服务
                print(
                    f"提醒：自动打开浏览器失败（{type(exc).__name__}: {exc}），"
                    f"请手动访问 {url}",
                    file=sys.stderr,
                )
                return
            if not opened:
                print(f"提醒：未能自动打开浏览器，请手动访问 {url}", file=sys.stderr)

        opener_thread = threading.Thread(
            target=_open_when_ready, name="afsim-lg-open-browser", daemon=True
        )
        opener_thread.start()

    run = runner or _default_run_server
    try:
        run(host=args.host, port=args.port, reload=args.reload)
    except ImportError:
        print(
            "缺少 web 依赖：请先安装 `pip install -e .[web]`",
            file=sys.stderr,
        )
        return 2
    except KeyboardInterrupt:  # pragma: no cover - 交互式终端 Ctrl+C
        return 0
    except OSError as exc:
        print(
            f"启动失败：服务无法监听 {args.host}:{args.port}"
            f"（{type(exc).__name__}: {exc}）；"
            "请确认端口未被占用或改用 --port 指定其他端口。",
            file=sys.stderr,
        )
        return 1
    finally:
        stop_event.set()
        if opener_thread is not None:
            opener_thread.join(timeout=1.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())