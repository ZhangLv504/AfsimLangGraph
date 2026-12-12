"""运行报告的文件发布入口。"""

import json
from pathlib import Path


def publish_manifest(run_dir: Path, report: dict) -> dict:
    """在其他产物完成后写入报告，成功才返回原字典。"""
    (run_dir / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report
