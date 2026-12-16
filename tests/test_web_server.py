"""S2-2 一键启动与冷启动自检测试：Web 启动入口 `--check`/端口探测/`--skip-check`/`--open`
与 Windows 启动脚本 `start-web.ps1` 的语法及参数解析校验。

全部使用临时路径、替身探测与本地回环套接字，不依赖真实 Ollama、MySQL、mission.exe、
uvicorn 或外部服务。
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from afsim_lg.application import env_check
from afsim_lg.application.env_check import EnvCheckItem, append_env_check
from afsim_lg.config import get_settings
from afsim_lg.web import server

PROJECT_ROOT = Path(__file__).resolve().parents[1]
START_SCRIPT = PROJECT_ROOT / "start-web.ps1"
GIB = 1024 ** 3
# 保存真实实现：autouse 夹具会把 server.probe_port_available 替换为恒可用替身
REAL_PROBE_PORT_AVAILABLE = server.probe_port_available


def make_settings(tmp_path: Path, **overrides):
    """构造全部指向临时目录的配置快照。"""
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    afsim_home = project_root / "afsim2.9en"
    afsim_bin = afsim_home / "bin"
    workspace_root = project_root / "workspace"
    values = dict(
        project_root=project_root,
        afsim_home=afsim_home,
        afsim_bin=afsim_bin,
        mission_exe=afsim_bin / "mission.exe",
        ollama_host="http://127.0.0.1:11434",
        llm_model="qwen2.5-coder-7b",
        behavior_llm_model="qwen2.5-coder-7b",
        embed_model="bge-m3",
        chroma_dir=project_root / "data" / "chroma",
        corpus_root=project_root / "afsim-tools",
        references_root=None,
        rag_dir=project_root / "data" / "rag",
        rag_backend="fts",
        workspace_root=workspace_root,
        runs_dir=workspace_root / "runs",
        model_backend="ollama",
        web_dist=project_root / "web" / "dist",
        web_max_workers=1,
        db_url="",
        cesium_token="",
        native_json_schema=False,
        requirement_spec_mode="off",
        corpus_collection="afsim_corpus",
        db_host="127.0.0.1",
        db_port=3306,
        db_name="afsim_bs_db",
        db_user="root",
        model_budget_sec=None,
    )
    values.update(overrides)
    return replace(get_settings(), **values)


def prepare_ready_env(settings) -> None:
    settings.mission_exe.parent.mkdir(parents=True, exist_ok=True)
    settings.mission_exe.write_text("exe", encoding="utf-8")
    settings.web_dist.mkdir(parents=True, exist_ok=True)
    (settings.web_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    settings.runs_dir.mkdir(parents=True, exist_ok=True)
    specs = settings.project_root / "equip_data" / "equipment_specs.jsonl"
    specs.parent.mkdir(parents=True, exist_ok=True)
    specs.write_text("{}\n", encoding="utf-8")
    catalog_dir = settings.project_root / "data" / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)
    (catalog_dir / "platforms.compiled.json").write_text("{}", encoding="utf-8")
    (catalog_dir / "weapons.compiled.json").write_text("{}", encoding="utf-8")
    settings.corpus_root.mkdir(parents=True, exist_ok=True)


def install_ready_probes(monkeypatch):
    monkeypatch.setattr(env_check, "_probe_writable", lambda directory: (True, ""))
    monkeypatch.setattr(
        env_check,
        "_python_facts",
        lambda: {
            "version": (3, 12, 9),
            "executable": r"D:\proj\.venv\Scripts\python.exe",
            "prefix": r"D:\proj\.venv",
            "in_venv": True,
        },
    )
    monkeypatch.setattr(
        env_check,
        "_fetch_ollama_models",
        lambda host, timeout: ["qwen2.5-coder-7b:latest"],
    )
    monkeypatch.setattr(
        env_check,
        "_disk_usage",
        lambda path: SimpleNamespace(free=int(50 * GIB), total=int(200 * GIB)),
    )


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """屏蔽宿主凭据与本地私密文件，所有配置指向临时目录，并默认端口可用。"""
    for name in (
        "AFSIM_DB_URL",
        "AFSIM_DB_PASSWORD",
        "AFSIM_CESIUM_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    import afsim_lg.config as config_mod

    monkeypatch.setattr(config_mod, "_local_config", lambda name: {})
    monkeypatch.setattr(config_mod, "_secret_text", lambda name: "")
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    monkeypatch.setattr(
        server,
        "probe_port_available",
        lambda host, port, **kwargs: (True, f"{host}:{port} 可用"),
    )
    return settings


# --------------------------------------------------------------------------- #
# 端口占用探测与替代端口建议
# --------------------------------------------------------------------------- #
def test_probe_port_available_with_real_local_listener():
    """本地回环临时端口上的真实监听套接字应判为占用，关闭后同一探测恢复可用。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        ok, detail = REAL_PROBE_PORT_AVAILABLE("127.0.0.1", port)
        assert ok is False
        assert str(port) in detail
        assert "监听" in detail or "绑定" in detail
    finally:
        listener.close()

    ok_after, _ = REAL_PROBE_PORT_AVAILABLE("127.0.0.1", port)
    assert ok_after is True


def test_probe_port_available_rejects_invalid_port():
    ok, detail = REAL_PROBE_PORT_AVAILABLE("127.0.0.1", 0)
    assert ok is False
    assert "1-65535" in detail

    ok, detail = REAL_PROBE_PORT_AVAILABLE("127.0.0.1", 70000)
    assert ok is False
    assert "1-65535" in detail


def test_suggest_free_port_skips_occupied_candidates():
    occupied = {8000, 8001}

    def fake_probe(host, port, **kwargs):
        return (port not in occupied, f"{host}:{port}")

    assert server.suggest_free_port("127.0.0.1", 8000, probe=fake_probe) == 8002
    assert server.suggest_free_port("127.0.0.1", 65535, probe=fake_probe) is None


def test_build_port_check_item_ok_and_conflict_advice():
    ok_item = server.build_port_check_item(
        "127.0.0.1", 8000, probe=lambda host, port: (True, "ok")
    )
    assert ok_item.key == "port"
    assert ok_item.label == "服务端口"
    assert ok_item.status == "ok"
    assert "8000" in ok_item.summary

    def probe(host, port, **kwargs):
        if port == 8000:
            return False, "127.0.0.1:8000 已有服务在监听"
        return (port == 8001, "")

    conflict = server.build_port_check_item("127.0.0.1", 8000, probe=probe)
    assert conflict.status == "fail"
    assert "已被占用" in conflict.summary
    assert "--port 8001" in conflict.advice
    assert "start-web.ps1 -Port 8001" in conflict.advice
    assert conflict.data["suggested_port"] == 8001


# --------------------------------------------------------------------------- #
# 启动前自检报告（复用 S2-1）
# --------------------------------------------------------------------------- #
def test_collect_startup_report_appends_port_and_recomputes_status(monkeypatch, tmp_path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)

    report = server.collect_startup_report(
        "127.0.0.1", 8000, settings=settings, port_probe=lambda h, p: (True, "ok")
    )
    assert [item.key for item in report.checks] == [
        "python",
        "frontend",
        "afsim",
        "models",
        "runs_dir",
        "assets",
        "database",
        "port",
    ]
    # 未配数据库是 warn，不阻塞
    assert report.status == "warn"
    port_item = report.checks[-1]
    assert port_item.status == "ok"
    assert port_item.data["port"] == 8000
    assert "\n" not in report.summary

    # 端口占用 → 报告整体 fail
    report_fail = server.collect_startup_report(
        "127.0.0.1",
        8000,
        settings=settings,
        port_probe=lambda h, p: (False, "127.0.0.1:8000 已有服务在监听")
        if p == 8000
        else (True, ""),
    )
    assert report_fail.status == "fail"
    assert report_fail.checks[-1].key == "port"
    assert report_fail.checks[-1].status == "fail"
    assert "--port 8001" in report_fail.checks[-1].advice


# --------------------------------------------------------------------------- #
# `--check`：仅自检，有阻塞 fail 返回非 0，纯 warn 返回 0
# --------------------------------------------------------------------------- #
def test_check_only_returns_zero_for_warn_only(monkeypatch, capsys):
    rc = server.main(["--check", "--port", "8000"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "环境诊断：提醒（WARN）" in out
    assert "[OK  ] Python 解释器" in out
    assert "[WARN] 数据库" in out
    assert "[OK  ] 服务端口" in out
    assert "配置摘要（已脱敏" in out


def test_check_only_returns_nonzero_for_blocking_fail(monkeypatch, capsys):
    def boom(host, timeout):
        raise RuntimeError("ConnectError: connection refused")

    monkeypatch.setattr(env_check, "_fetch_ollama_models", boom)
    rc = server.main(["--check", "--port", "8000"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "环境诊断：失败（FAIL）" in captured.out
    assert "[FAIL] 模型服务" in captured.out
    assert "Traceback" not in captured.out
    assert "Traceback" not in captured.err


def test_check_only_port_conflict_is_reported(monkeypatch, capsys):
    def probe(host, port, **kwargs):
        if port == 8000:
            return False, "127.0.0.1:8000 已有服务在监听"
        return (port == 8001, "")

    monkeypatch.setattr(server, "probe_port_available", probe)
    rc = server.main(["--check", "--port", "8000"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "[FAIL] 服务端口" in out
    assert "--port 8001" in out


def test_invalid_port_is_rejected(capsys):
    rc = server.main(["--port", "70000"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "--port 必须在 1-65535 之间" in captured.err


# --------------------------------------------------------------------------- #
# 正常启动：端口占用提示、--skip-check、摘要打印、--open 注入
# --------------------------------------------------------------------------- #
def test_port_conflict_prints_friendly_message_without_runner(monkeypatch, capsys):
    monkeypatch.setattr(
        server,
        "probe_port_available",
        lambda host, port, **kwargs: (False, "127.0.0.1:8000 已有服务在监听"),
    )
    monkeypatch.setattr(server, "suggest_free_port", lambda host, port, **kwargs: 8001)
    calls = []

    def fake_runner(**kwargs):
        calls.append(kwargs)

    rc = server.main(["--port", "8000"], runner=fake_runner)
    captured = capsys.readouterr()
    assert rc == 1
    assert calls == []
    assert "端口 127.0.0.1:8000 已被占用" in captured.err
    assert "--port 8001" in captured.err
    assert "start-web.ps1 -Port 8001" in captured.err
    assert "Traceback" not in captured.err


def test_startup_prints_lightweight_summary_by_default(monkeypatch, capsys):
    calls = []

    def fake_runner(**kwargs):
        calls.append(kwargs)

    rc = server.main(["--port", "8123"], runner=fake_runner)
    out = capsys.readouterr().out
    assert rc == 0
    assert "启动前自检：" in out
    assert "[WARN] 数据库" in out
    assert "B/S 工作台：http://127.0.0.1:8123/" in out
    assert len(calls) == 1
    assert calls[0] == {"host": "127.0.0.1", "port": 8123, "reload": False}


def test_skip_check_skips_summary_but_still_starts(monkeypatch, capsys):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("--skip-check 不应执行启动前自检")

    monkeypatch.setattr(server, "collect_startup_report", fail_if_called)
    calls = []

    def fake_runner(**kwargs):
        calls.append(kwargs)

    rc = server.main(["--port", "8124", "--skip-check"], runner=fake_runner)
    out = capsys.readouterr().out
    assert rc == 0
    assert "启动前自检：" not in out
    assert "B/S 工作台：http://127.0.0.1:8124/" in out
    assert len(calls) == 1


def test_open_callback_injection_and_wildcard_host(monkeypatch, capsys):
    opened: list[str] = []
    opened_event = threading.Event()

    def fake_opener(url: str) -> bool:
        opened.append(url)
        opened_event.set()
        return True

    def fake_runner(**kwargs):
        # 自定义 runner 模拟 uvicorn 阻塞运行，直到浏览器回调被触发
        assert opened_event.wait(2.0)

    # 不带 --open 不调用浏览器打开回调
    rc = server.main(
        ["--port", "8125", "--skip-check"],
        runner=lambda **kwargs: None,
        browser_opener=lambda url: False,
    )
    assert rc == 0
    assert opened == []

    # 带 --open 调用注入回调，通配地址折算为回环地址
    rc = server.main(
        ["--host", "0.0.0.0", "--port", "8126", "--skip-check", "--open"],
        runner=fake_runner,
        browser_opener=fake_opener,
        ready_waiter=lambda host, port, stop_event: True,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert opened == ["http://127.0.0.1:8126/"]
    assert "B/S 工作台：http://127.0.0.1:8126/" in out


def test_open_callback_failure_does_not_block_server(capsys):
    calls = []
    attempted = threading.Event()

    def boom_opener(url: str) -> bool:
        attempted.set()
        raise RuntimeError("no browser")

    def fake_runner(**kwargs):
        calls.append(kwargs)
        assert attempted.wait(2.0)

    rc = server.main(
        ["--port", "8127", "--skip-check", "--open"],
        runner=fake_runner,
        browser_opener=boom_opener,
        ready_waiter=lambda host, port, stop_event: True,
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert len(calls) == 1
    assert "自动打开浏览器失败" in captured.err
    assert "http://127.0.0.1:8127/" in captured.err


def test_open_waits_for_ready_before_opening(capsys):
    """`--open` 必须等就绪等待函数确认后再调用浏览器回调（验证调用顺序）。"""
    order: list[str] = []
    waiter_started = threading.Event()
    allow_ready = threading.Event()
    opened = threading.Event()

    def ready_waiter(host: str, port: int, stop_event: threading.Event) -> bool:
        order.append("wait_ready_start")
        waiter_started.set()
        assert allow_ready.wait(2.0)
        order.append("ready")
        return True

    def fake_opener(url: str) -> bool:
        order.append("open")
        opened.set()
        return True

    def fake_runner(**kwargs):
        assert waiter_started.wait(2.0)
        # 就绪信号尚未放行前不得打开浏览器
        assert not opened.is_set()
        assert "open" not in order
        allow_ready.set()
        assert opened.wait(2.0)
        order.append("run_return")

    rc = server.main(
        ["--port", "8129", "--skip-check", "--open"],
        runner=fake_runner,
        browser_opener=fake_opener,
        ready_waiter=ready_waiter,
    )
    assert rc == 0
    assert order == ["wait_ready_start", "ready", "open", "run_return"]


def test_open_not_called_when_runner_fails(capsys):
    """启动失败（缺 uvicorn / 绑定失败）时绝不打开死链浏览器标签页。"""
    for exc_type, expected_rc in ((ImportError, 2), (OSError, 1)):
        opened: list[str] = []
        waiter_started = threading.Event()

        def ready_waiter(host: str, port: int, stop_event: threading.Event) -> bool:
            waiter_started.set()
            # 模拟服务一直未就绪：直到 stop_event 被置位才返回 False
            stop_event.wait(2.0)
            return False

        def fake_runner(**kwargs):
            # 确保后台打开线程已进入就绪等待后再模拟启动失败
            assert waiter_started.wait(2.0)
            raise exc_type("boom")

        rc = server.main(
            ["--port", "8130", "--skip-check", "--open"],
            runner=fake_runner,
            browser_opener=lambda url: opened.append(url) or True,
            ready_waiter=ready_waiter,
        )
        captured = capsys.readouterr()
        assert rc == expected_rc
        assert opened == []
        assert "Traceback" not in captured.err


def test_wait_for_server_ready_default_probe():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        assert (
            server.wait_for_server_ready(
                "127.0.0.1", port, threading.Event(), timeout=1.0, interval=0.02
            )
            is True
        )
    finally:
        listener.close()

    # stop_event 置位时立即返回 False，不等待超时
    stop = threading.Event()
    stop.set()
    assert (
        server.wait_for_server_ready(
            "127.0.0.1", port, stop, timeout=5.0, interval=0.02
        )
        is False
    )


def test_max_workers_non_positive_is_rejected(capsys):
    for bad in ("0", "-1"):
        rc = server.main(["--max-workers", bad, "--skip-check"])
        captured = capsys.readouterr()
        assert rc == 2
        assert "--max-workers 必须大于 0" in captured.err
        assert "Traceback" not in captured.err


def test_db_url_and_max_workers_refresh_settings_cache(monkeypatch, tmp_path, capsys):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    cleared: list[int] = []
    observed: dict[str, object] = {}

    def fake_get_settings():
        return settings

    fake_get_settings.cache_clear = lambda: cleared.append(1)
    monkeypatch.setattr(server, "get_settings", fake_get_settings)
    monkeypatch.setenv("AFSIM_DB_URL", "old-dsn")
    monkeypatch.setenv("AFSIM_WEB_MAX_WORKERS", "1")

    def fake_collect(host, port, **kwargs):
        observed["cleared"] = list(cleared)
        observed["db_url"] = os.environ.get("AFSIM_DB_URL")
        observed["workers"] = os.environ.get("AFSIM_WEB_MAX_WORKERS")
        return env_check.collect_env_report(
            settings,
            database={
                "key": "database",
                "label": "数据库",
                "status": "ok",
                "summary": "已连接",
                "detail": "",
                "advice": "",
                "data": {"configured": True, "reachable": True},
            },
        )

    monkeypatch.setattr(server, "collect_startup_report", fake_collect)
    rc = server.main(
        [
            "--check",
            "--db-url",
            "mysql+pymysql://root:pw@127.0.0.1:3306/db",
            "--max-workers",
            "3",
        ]
    )
    assert rc == 0
    # 环境变量写入后、后续自检读取配置前刷新了配置单例缓存
    assert observed["cleared"] == [1]
    assert observed["db_url"] == "mysql+pymysql://root:pw@127.0.0.1:3306/db"
    assert observed["workers"] == "3"


def test_append_env_check_recomputes_status_and_summary(monkeypatch, tmp_path):
    settings = make_settings(tmp_path)
    prepare_ready_env(settings)
    install_ready_probes(monkeypatch)
    base = env_check.collect_env_report(
        settings,
        database={
            "key": "database",
            "label": "数据库",
            "status": "ok",
            "summary": "已连接",
            "detail": "",
            "advice": "",
            "data": {"configured": True, "reachable": True},
        },
    )
    assert base.status == "ok"
    assert len(base.checks) == 7

    warn_item = EnvCheckItem(
        key="extra", label="附加项", status="warn", summary="提醒项"
    )
    report_warn = append_env_check(base, warn_item)
    assert report_warn.status == "warn"
    assert len(report_warn.checks) == 8
    assert "有提醒" in report_warn.summary
    # 原报告不被修改
    assert base.status == "ok" and len(base.checks) == 7

    fail_item = EnvCheckItem(
        key="extra", label="附加项", status="fail", summary="阻塞项"
    )
    report_fail = append_env_check(report_warn, fail_item)
    assert report_fail.status == "fail"
    assert len(report_fail.checks) == 9
    assert "未通过" in report_fail.summary


def test_probe_port_available_strips_ipv6_brackets(monkeypatch):
    class FakeSocket:
        def __init__(self, *args, **kwargs):
            self.bound = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def setsockopt(self, *args):
            pass

        def bind(self, address):
            self.bound = address

    fake_sock = FakeSocket()

    def refuse_connect(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(server.socket, "socket", lambda *a, **k: fake_sock)
    monkeypatch.setattr(server.socket, "create_connection", refuse_connect)
    ok, detail = REAL_PROBE_PORT_AVAILABLE("[::1]", 8123)
    assert ok is True
    assert fake_sock.bound == ("::1", 8123)
    assert server.format_server_url("[::1]", 8123) == "http://[::1]:8123/"


def test_runner_import_and_bind_errors_are_friendly(capsys):
    def import_boom(**kwargs):
        raise ImportError("uvicorn missing")

    rc = server.main(["--port", "8128", "--skip-check"], runner=import_boom)
    captured = capsys.readouterr()
    assert rc == 2
    assert "缺少 web 依赖" in captured.err

    def bind_boom(**kwargs):
        raise OSError("address already in use")

    rc = server.main(["--port", "8128", "--skip-check"], runner=bind_boom)
    captured = capsys.readouterr()
    assert rc == 1
    assert "启动失败：服务无法监听" in captured.err
    assert "--port" in captured.err
    assert "Traceback" not in captured.err


# --------------------------------------------------------------------------- #
# Windows 一键启动脚本 `start-web.ps1`
# --------------------------------------------------------------------------- #
def _powershell_exe() -> str | None:
    if sys.platform != "win32":
        return None
    exe = Path("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    return str(exe) if exe.is_file() else None


def test_start_web_script_utf8_bom_and_static_checks():
    raw = START_SCRIPT.read_bytes()
    # Windows PowerShell 5.1 读取无 BOM 脚本会按系统 ANSI 解码导致中文乱码
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")

    assert ".venv\\Scripts\\python.exe" in text
    assert "npm.cmd run build" in text
    assert "web\\dist\\index.html" in text
    assert "--check" in text
    assert "--open" in text
    assert "--skip-check" in text
    # 参数：-Port / -Host（别名）/ -Build / -CheckOnly / -NoBrowser
    for token in ("$Port", "$Build", "$CheckOnly", "$NoBrowser"):
        assert token in text
    assert "[Alias(\"Host\")]" in text or "[Alias('Host')]" in text
    assert "ListenHost" in text

    # 纯本地单机：不修改任何进程/机器级环境变量，不调用持久化配置命令
    assert not re.search(r"\$env:\w+\s*=", text, re.IGNORECASE)
    assert "SetEnvironmentVariable" not in text
    assert "setx " not in text.lower()

    # -CheckOnly 严格只读：前端产物检测/构建提示包在 `if (-not $CheckOnly)` 内
    assert re.search(
        r"if \(-not \$CheckOnly\) \{\s*if \(-not \(Test-Path -LiteralPath \$IndexHtml\)\)",
        text,
        re.DOTALL,
    )
    # PowerShell 5.1 原生命令 stderr 容错：调用 npm/python 期间临时用 Continue 并在 finally 还原
    assert text.count('$ErrorActionPreference = "Continue"') >= 2
    assert text.count("$ErrorActionPreference = $PrevBuildErrorAction") == 1
    assert text.count("$ErrorActionPreference = $PrevRunErrorAction") == 1
    assert '& "npm.cmd" run build' in text
    assert "& $Python @ServerArgs" in text


@pytest.mark.skipif(_powershell_exe() is None, reason="仅在 Windows PowerShell 环境校验脚本")
def test_start_web_script_parses_under_windows_powershell():
    ps = _powershell_exe()
    assert ps is not None
    script = (
        "$p = $env:AFSIM_LANGGRAPH_START_SCRIPT; "
        "$tokens = $null; $errors = $null; "
        "$ast = [System.Management.Automation.Language.Parser]::ParseFile("
        "$p, [ref]$tokens, [ref]$errors); "
        "if ($errors.Count -gt 0) { "
        "$errors | ForEach-Object { Write-Output ('ERR:' + $_.Message) }; exit 1 }; "
        "if ($ast.ParamBlock) { "
        "$ast.ParamBlock.Parameters | ForEach-Object { "
        "Write-Output ('PARAM:' + $_.Name.VariablePath.UserPath + '|' + "
        "(($_.Attributes | ForEach-Object { $_.Extent.Text }) -join ',')) } }; "
        "Write-Output 'PARSE_OK'"
    )
    env = dict(os.environ)
    env["AFSIM_LANGGRAPH_START_SCRIPT"] = str(START_SCRIPT)
    result = subprocess.run(
        [ps, "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PARSE_OK" in result.stdout
    assert "PARAM:Port|" in result.stdout
    assert "PARAM:ListenHost|" in result.stdout
    assert "Alias(\"Host\")" in result.stdout or "Alias('Host')" in result.stdout
    assert "PARAM:Build|" in result.stdout
    assert "PARAM:CheckOnly|" in result.stdout
    assert "PARAM:NoBrowser|" in result.stdout


@pytest.mark.skipif(_powershell_exe() is None, reason="仅在 Windows PowerShell 环境校验脚本")
def test_start_web_script_rejects_invalid_port_without_side_effects(tmp_path: Path):
    """脚本在参数校验阶段即退出，不触碰 Python/前端构建/外部服务。"""
    ps = _powershell_exe()
    assert ps is not None
    result = subprocess.run(
        [
            ps,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(START_SCRIPT),
            "-Port",
            "70000",
            "-CheckOnly",
        ],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 2
    combined = result.stdout.decode("utf-8", errors="replace") + result.stderr.decode(
        "utf-8", errors="replace"
    )
    if not combined.strip():
        # PowerShell 5.1 重定向输出可能为系统 ANSI 编码
        combined = result.stdout.decode("mbcs", errors="replace")
    assert "1-65535" in combined