"""统一资产库运行时查询与严格型号解析。

运行时只读取预编译好的干净资产表（缺省时自动降级仅加载 `curated_overlay`），
并提供确定性分层解析：绝不做纯数字、通用装备缩写或平台名子串的宽松猜测。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from afsim_lg.assets.compiler import (
    DEFAULT_COMPILED_PATH,
    DEFAULT_OVERLAY_PATH,
    compile_catalog,
)
from afsim_lg.assets.models import PlatformProfile, Resolution, SCHEMA_VERSION

# 中文军语简称到语料英文型号词的显式桥接表
CORPUS_ALIASES: dict[str, str] = {
    "苏57": "Su-57",
    "枭龙": "JF-17",
    "红旗9": "HQ-9",
    "东风21": "DF-21",
    "815a": "Type 815A",
    "815a电子侦察船": "Type 815A",
    "爱国者": "Patriot",
    "萨德": "THAAD",
    "尼米兹": "Nimitz",
    "尼米兹级": "Nimitz",
    "伯克": "Arleigh Burke",
    "伯克级": "Arleigh Burke",
    "基洛": "Kilo",
    "基洛级": "Kilo",
    "超级大黄蜂": "Super Hornet",
    "大黄蜂": "Hornet",
    "同温层堡垒": "Stratofortress",
    "枪骑兵": "Lancer",
    "支点": "Fulcrum",
    "侧卫": "Flanker",
    "全球鹰": "Global Hawk",
    "白天鹅": "Blackjack",
    "台风": "Typhoon",
    "阵风": "Rafale",
}

# 通用装备缩写与兵种泛称：绝不允许被模糊匹配成某台具体装备
NON_MODEL_WORDS = frozenset(
    {
        "radar",
        "eoir",
        "esm",
        "jammer",
        "comm",
        "sar",
        "irst",
        "aam",
        "sam",
        "arm",
        "tbm",
        "atgm",
        "gun",
        "spaa",
        "artillery",
        "rocket",
        "mortar",
        "fighter",
        "awacs",
        "uav",
        "ucav",
        "tanker",
        "transport",
        "bomber",
        "helicopter",
        "tank",
        "ifv",
        "spg",
        "submarine",
        "destroyer",
        "frigate",
        "carrier",
        "truck",
        "recon",
        "ew",
        "雷达",
        "雷达站",
        "光电",
        "红外",
        "电子侦察",
        "干扰机",
        "数据链",
        "无线电",
        "通信",
        "战斗机",
        "预警机",
        "无人机",
        "加油机",
        "运输机",
        "轰炸机",
        "直升机",
        "侦察机",
        "电子战飞机",
        "潜艇",
        "驱逐舰",
        "护卫舰",
        "航母",
        "航空母舰",
        "坦克",
        "主战坦克",
        "步战车",
        "自行火炮",
        "卡车",
        "运输车",
        "防空阵地",
        "指挥所",
        "通信枢纽",
        "观通站",
        "电子对抗站",
    }
)

_SIDE_PREFIX = re.compile(r"^(red|blue|green|white)_", re.IGNORECASE)
_PUNCTUATION = re.compile(r"[\s\-_/.,()（）\[\]{}·]+")
_SEPARATORS = r"[\s\-_/.,()\[\]{}·（）]*"
_DIGITS_ONLY = re.compile(r"^[0-9]+$")
_HAS_ALPHA = re.compile(r"[a-zA-Z]")
_HAS_DIGIT = re.compile(r"[0-9]")
_DECIMAL_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
MAX_CANDIDATES = 10


def normalize(text: str) -> str:
    """统一大小写并去掉标点分隔符，让 `F-35A` 与 `f 35a` 对齐。"""
    value = unicodedata.normalize("NFKC", text).casefold()
    return _PUNCTUATION.sub("", value)


def _is_rejected_query(text: str) -> bool:
    """拦截纯数字（经纬度/时长）与通用泛称，防止污染解析。"""
    stripped = text.strip()
    if not stripped:
        return True
    if _DECIMAL_NUMBER.fullmatch(stripped):
        return True
    key = normalize(stripped)
    if not key or _DIGITS_ONLY.fullmatch(key):
        return True
    if key in NON_MODEL_WORDS:
        return True
    if _SIDE_PREFIX.match(stripped):
        remainder = _SIDE_PREFIX.sub("", stripped)
        if normalize(remainder) in NON_MODEL_WORDS:
            return True
    return False


def _token_pattern(term: str) -> re.Pattern[str]:
    """带词首/词尾边界的正则，避免 `J-20` 误中 `KJ-2000` 或 `B-52H` 误中 `B 52 Hercules`。"""
    chars = list(normalize(term))
    body = _SEPARATORS.join(re.escape(char) for char in chars)
    # 字母结尾的型号（如 B-52H、Patriot）后不能跟字母，数字结尾的后不能跟数字（防 J-20 命中 J-200）
    tail = r"(?![0-9a-zA-Z])" if chars and chars[-1].isalpha() else r"(?![0-9])"
    return re.compile(rf"(?<![0-9a-zA-Z]){body}{tail}", re.IGNORECASE)


def _is_eligible_token(text: str) -> bool:
    """只有带明确型号特征（字母+数字，或长度≥4 的非泛称专名）才走 token 检索。"""
    stripped = text.strip()
    if _HAS_ALPHA.search(stripped) and _HAS_DIGIT.search(stripped):
        return True
    return len(normalize(stripped)) >= 4


class PlatformCatalog:
    """统一平台资产库：单一入口管理 `curated` 与 `corpus` 档案。"""

    def __init__(
        self,
        profiles: tuple[PlatformProfile, ...],
        summary: dict[str, Any] | None = None,
    ) -> None:
        self.profiles = profiles
        self._summary = dict(summary or {})
        self._by_key: dict[str, PlatformProfile] = {}
        self._by_corpus_id: dict[str, PlatformProfile] = {}
        self._curated_aliases: dict[str, PlatformProfile] = {}
        for profile in profiles:
            self._by_key[profile.key.lower()] = profile
            if profile.corpus_id:
                self._by_corpus_id[profile.corpus_id.lower()] = profile
            if profile.tier == "curated":
                self._curated_aliases[normalize(profile.label)] = profile
                for alias in profile.aliases:
                    self._curated_aliases[normalize(alias)] = profile

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlatformCatalog:
        """从编译字典构建资产库。"""
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"不支持的资产库版本：{data.get('schema_version')}")
        profiles = tuple(
            PlatformProfile.from_dict(item) for item in data.get("profiles") or ()
        )
        return cls(profiles, data.get("summary"))

    @classmethod
    def load(
        cls,
        *,
        compiled_path: Path | None = None,
        overlay_path: Path | None = None,
    ) -> PlatformCatalog:
        """加载资产库；若编译文件不存在则降级仅加载内置 `curated_overlay`。"""
        target = Path(compiled_path) if compiled_path is not None else DEFAULT_COMPILED_PATH
        if target.is_file():
            with target.open(encoding="utf-8") as handle:
                return cls.from_dict(json.load(handle))
        compiled = compile_catalog(
            overlay_path=overlay_path or DEFAULT_OVERLAY_PATH,
            require_corpus=False,
        )
        return cls.from_dict(compiled)

    def __len__(self) -> int:
        return len(self.profiles)

    def __iter__(self) -> Iterator[PlatformProfile]:
        return iter(self.profiles)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        lowered = key.strip().lower()
        return lowered in self._by_key or lowered in self._by_corpus_id

    def get(self, key: str) -> PlatformProfile:
        """按主键或绑定的 `corpus_id` 获取平台档案。"""
        lowered = key.strip().lower()
        if lowered in self._by_key:
            return self._by_key[lowered]
        if lowered in self._by_corpus_id:
            return self._by_corpus_id[lowered]
        raise KeyError(f"资产库中没有平台：{key}")

    def by_tier(self, tier: str) -> tuple[PlatformProfile, ...]:
        """按等级返回档案（`curated` 或 `corpus`）。"""
        return tuple(profile for profile in self.profiles if profile.tier == tier)

    def summary(self) -> dict[str, Any]:
        """返回资产库统计摘要。"""
        return {
            "total": len(self.profiles),
            "by_tier": dict(Counter(profile.tier for profile in self.profiles)),
            "by_domain": dict(Counter(profile.domain for profile in self.profiles)),
            "by_role_key_source": dict(
                Counter(profile.role_key_source for profile in self.profiles)
            ),
            **self._summary,
        }

    def _search_token(self, term: str) -> list[PlatformProfile]:
        if not normalize(term):
            return []
        pattern = _token_pattern(term)
        hits = [
            profile
            for profile in self.profiles
            if (profile.name_en and pattern.search(profile.name_en))
            or (profile.name_zh and pattern.search(profile.name_zh))
            or pattern.search(profile.label)
        ]
        return sorted(hits, key=lambda item: (0 if item.tier == "curated" else 1, item.key))

    def resolve(self, query: str) -> Resolution:
        """按严格分级规则把用户装备名解析为 `PlatformProfile`。

        Args:
            query: 装备主键、简称或型号名。

        Returns:
            解析结果；纯数字与通用泛称直接返回 `miss`，多义时返回 `ambiguous` 与候选。
        """
        text = (query or "").strip()
        if not text:
            return Resolution(None, "miss")

        lowered = text.lower()
        if lowered in self._by_key:
            return Resolution(self._by_key[lowered], "exact_key")
        if lowered in self._by_corpus_id:
            return Resolution(self._by_corpus_id[lowered], "exact_key")

        if _is_rejected_query(text):
            return Resolution(None, "miss")

        key = normalize(text)
        curated = self._curated_aliases.get(key)
        if curated is not None:
            return Resolution(curated, "curated_alias")

        exact_hits = [
            profile
            for profile in self.profiles
            if text in {profile.label, profile.name_en, profile.name_zh}
        ]
        if len(exact_hits) == 1:
            return Resolution(exact_hits[0], "exact_name")
        if len(exact_hits) > 1:
            return Resolution(None, "ambiguous", _candidates(exact_hits))

        norm_hits = [
            profile
            for profile in self.profiles
            if key in {normalize(profile.label), normalize(profile.name_en), normalize(profile.name_zh)}
            - {""}
        ]
        if len(norm_hits) == 1:
            return Resolution(norm_hits[0], "normalized")
        if len(norm_hits) > 1:
            return Resolution(None, "ambiguous", _candidates(norm_hits))

        alias_term = CORPUS_ALIASES.get(key)
        if alias_term:
            hits = self._search_token(alias_term)
            if len(hits) == 1:
                return Resolution(hits[0], "alias")
            if hits:
                return Resolution(None, "ambiguous", _candidates(hits))
            return Resolution(None, "miss")

        if _is_eligible_token(text):
            hits = self._search_token(text)
            if len(hits) == 1:
                return Resolution(hits[0], "token")
            if hits:
                return Resolution(None, "ambiguous", _candidates(hits))

        return Resolution(None, "miss")


def _candidates(profiles: list[PlatformProfile]) -> tuple[str, ...]:
    return tuple(profile.key for profile in profiles[:MAX_CANDIDATES])


@lru_cache(maxsize=1)
def default_catalog() -> PlatformCatalog:
    """返回进程内缓存的默认平台资产库。"""
    return PlatformCatalog.load()


__all__ = [
    "CORPUS_ALIASES",
    "NON_MODEL_WORDS",
    "PlatformCatalog",
    "default_catalog",
    "normalize",
]
