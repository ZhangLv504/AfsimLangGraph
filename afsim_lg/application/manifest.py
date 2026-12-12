"""运行报告的文件发布入口。"""

import json
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile


class ManifestPublishError(RuntimeError):
    """报告未成功发布，调用方不得依据旧文件认定本次运行成功。"""


def publish_manifest(run_dir: Path, report: dict) -> dict:
    """关闭并校验同目录临时文件，替换成功后才返回原报告。"""
    temporary = None
    try:
        text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=run_dir,
            prefix=".manifest-", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(text)

        # Windows 下替换前必须先关闭文件。逐字核对也能拦住截断后仍合法的 JSON。
        actual = temporary.read_text(encoding="utf-8")
        if actual != text or not isinstance(json.loads(actual), dict):
            raise ValueError("报告内容校验失败")
        temporary.replace(run_dir / "manifest.json")
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        if temporary is not None:
            # 只清理本次创建的临时文件，清理失败不掩盖原始异常。
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
        raise ManifestPublishError("无法发布 manifest.json，请检查运行目录和报告内容") from exc
    return report
