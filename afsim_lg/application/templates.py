"""S3-3-3 常用想定模板：本地 JSON 文件持久化，不依赖数据库与生成链路。

模板只保存「名称 + 需求原文 + mode + format」，属于用户个人的快捷输入，
因此单机优先：默认落在 `workspace/templates.json`（工作区运行目录之外），
不新增数据库表、不改 `manifest.json` 与导出契约；数据库未配置时同样可用。
写入采用同目录临时文件 + `os.replace` 原子替换，进程内用锁串行化。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict

SCHEMA_VERSION = 1
MAX_TEMPLATES = 100
NAME_MAX = 80
REQUIREMENT_MAX = 4000
VALID_MODES = ("laydown", "tactic")
VALID_FORMATS = ("single", "blueprint")


class TemplateError(ValueError):
    """模板输入不合法（名称/需求为空、模式或格式不支持、数量超限）。"""


class TemplateStoreError(RuntimeError):
    """模板文件损坏或读写失败。"""


class ScenarioTemplate(BaseModel):
    """一条常用模板：字段与 `web/src/api/types.ts` 的 `ScenarioTemplate` 对齐。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    requirement: str
    mode: str
    format: str
    created_at: str
    updated_at: str


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _clean_name(name: str) -> str:
    """模板名称：折叠空白后去首尾空格，空名或超长直接拒绝。"""
    cleaned = " ".join(str(name or "").split())
    if not cleaned:
        raise TemplateError("模板名称不能为空")
    if len(cleaned) > NAME_MAX:
        raise TemplateError(f"模板名称不能超过 {NAME_MAX} 个字符")
    return cleaned


def _clean_requirement(requirement: str) -> str:
    cleaned = str(requirement or "").strip()
    if not cleaned:
        raise TemplateError("需求原文不能为空")
    if len(cleaned) > REQUIREMENT_MAX:
        raise TemplateError(f"需求原文不能超过 {REQUIREMENT_MAX} 个字符")
    return cleaned


def _clean_choice(value: str, allowed: tuple[str, ...], label: str) -> str:
    cleaned = str(value or "").strip()
    if cleaned not in allowed:
        raise TemplateError(f"{label}仅支持：{'/'.join(allowed)}")
    return cleaned


class TemplateStore:
    """单文件 JSON 模板仓库；每次调用都重新读盘，外部改动不会被视为脏缓存。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> list[ScenarioTemplate]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TemplateStoreError(f"模板文件无法读取：{exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            raise TemplateStoreError("模板文件格式不正确：缺少 items 列表")
        if raw.get("schema_version") != SCHEMA_VERSION:
            raise TemplateStoreError(
                f"模板文件版本不受支持：{raw.get('schema_version')!r}"
            )
        items: list[ScenarioTemplate] = []
        for entry in raw["items"]:
            if not isinstance(entry, dict):
                raise TemplateStoreError("模板文件格式不正确：条目必须是对象")
            try:
                item = ScenarioTemplate.model_validate(entry)
            except ValueError as exc:
                raise TemplateStoreError(f"模板文件条目无效：{exc}") from exc
            if (
                not item.id.strip()
                or not item.name.strip()
                or not item.requirement.strip()
                or len(item.name.strip()) > NAME_MAX
                or len(item.requirement.strip()) > REQUIREMENT_MAX
            ):
                raise TemplateStoreError(
                    "模板文件条目无效：id/name/requirement 不能为空或超长"
                )
            if item.mode not in VALID_MODES or item.format not in VALID_FORMATS:
                raise TemplateStoreError("模板文件条目无效：mode 或 format 不受支持")
            items.append(item)
        return items

    def _write(self, items: list[ScenarioTemplate]) -> None:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "items": [item.model_dump() for item in items],
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                os.replace(temp_name, self.path)
            except BaseException:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise TemplateStoreError(f"模板文件写入失败：{exc}") from exc

    def list(self) -> list[dict]:
        """列出全部模板（最近更新的在前）。"""
        with self._lock:
            return [item.model_dump() for item in self._read()]

    def save(self, name: str, requirement: str, mode: str, format: str) -> dict:  # noqa: A002
        """新建或按名称覆盖模板；同名覆盖保留原 id 与创建时间。"""
        cleaned_name = _clean_name(name)
        cleaned_requirement = _clean_requirement(requirement)
        cleaned_mode = _clean_choice(mode, VALID_MODES, "生成模式")
        cleaned_format = _clean_choice(format, VALID_FORMATS, "输出格式")
        with self._lock:
            items = self._read()
            existing = next((item for item in items if item.name == cleaned_name), None)
            now = _now()
            if existing is None:
                if len(items) >= MAX_TEMPLATES:
                    raise TemplateError(f"常用模板最多保存 {MAX_TEMPLATES} 个，请先删除旧模板")
                saved = ScenarioTemplate(
                    id=f"tpl-{os.urandom(8).hex()}",
                    name=cleaned_name,
                    requirement=cleaned_requirement,
                    mode=cleaned_mode,
                    format=cleaned_format,
                    created_at=now,
                    updated_at=now,
                )
            else:
                saved = existing.model_copy(
                    update={
                        "requirement": cleaned_requirement,
                        "mode": cleaned_mode,
                        "format": cleaned_format,
                        "updated_at": now,
                    }
                )
            remaining = [item for item in items if item.name != cleaned_name]
            self._write([saved, *remaining])
            return saved.model_dump()

    def delete(self, template_id: str) -> bool:
        """按 id 删除模板；不存在返回 False。"""
        with self._lock:
            items = self._read()
            remaining = [item for item in items if item.id != template_id]
            if len(remaining) == len(items):
                return False
            self._write(remaining)
            return True