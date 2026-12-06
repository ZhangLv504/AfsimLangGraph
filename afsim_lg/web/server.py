"""`afsim-lg-web` 启动入口：解析参数并以工厂模式拉起 uvicorn。

开发期前端跑 Vite（`npm run dev`，代理 `/api`）；交付期 `web/dist/` 存在时由
FastAPI 直接静态托管，单进程即可对外服务。
"""

from __future__ import annotations

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    """启动 B/S 服务。

    Args:
        argv: 命令行参数；None 用 `sys.argv`。

    Returns:
        进程退出码。
    """
    parser = argparse.ArgumentParser(
        prog="afsim-lg-web", description="AfsimLangGraph B/S 工作台后端"
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="开发期热重载")
    parser.add_argument("--db-url", help="覆盖数据库 DSN（写入 AFSIM_DB_URL）")
    parser.add_argument(
        "--max-workers",
        type=int,
        help="生成任务并发上限，默认 1（串行，保护本地推理与仿真）",
    )
    args = parser.parse_args(argv)

    # 工厂模式下 uvicorn 无法传参，统一通过环境变量注入配置层
    if args.db_url:
        os.environ["AFSIM_DB_URL"] = args.db_url
    if args.max_workers:
        os.environ["AFSIM_WEB_MAX_WORKERS"] = str(args.max_workers)

    try:
        import uvicorn
    except ImportError:  # pragma: no cover - 只有缺依赖的环境才会走到
        print(
            "缺少 web 依赖：请先安装 `pip install -e .[web]`",
            file=sys.stderr,
        )
        return 2

    print(f"B/S 工作台：http://{args.host}:{args.port}")
    uvicorn.run(
        "afsim_lg.web.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
