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
    DEFAULT_COMPILED_WEAPONS_PATH,
    DEFAULT_OVERLAY_PATH,
    compile_catalog,
)
from afsim_lg.assets.models import (
    PlatformProfile,
    Resolution,
    SCHEMA_VERSION,
    WeaponProfile,
)

# 中文军语简称到语料英文型号词的显式桥接表
CORPUS_ALIASES: dict[str, str] = {
    "苏57": "Su-57",
    "枭龙": "JF-17",
    "运8": "Y-8F-200W",
    "p8a": "p_8a_poseidon",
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
_PUNCTUATION = re.compile(r"[\u2010-\u2015\u2212\s\-_/.,()（）\[\]{}·]+")
_SEPARATORS = r"[\u2010-\u2015\u2212\s\-_/.,()\[\]{}·（）]*"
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
            direct = self._by_key.get(alias_term.lower())
            if direct is not None:
                return Resolution(direct, "alias")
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


class WeaponCatalog:
    """统一武器档案：严格按型号名匹配，不做模糊猜测。"""

    def __init__(
        self,
        weapons: tuple[WeaponProfile, ...] = (),
        summary: dict[str, Any] | None = None,
    ) -> None:
        self.weapons = tuple(weapons)
        self._summary = dict(summary or {})
        self._by_key = {weapon.key.lower(): weapon for weapon in weapons}
        # 同一别名可能挂在多个型号上（多国同型弹药），记下冲突集合：
        # find_mention 遇到歧义直接放弃，绝不猜一个。
        owners: dict[str, set[str]] = {}
        for weapon in weapons:
            for term in weapon.search_terms:
                owners.setdefault(term.casefold(), set()).add(weapon.key)
        self._ambiguous_terms = frozenset(
            term for term, keys in owners.items() if len(keys) > 1
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WeaponCatalog:
        """从编译产物恢复武器档案。"""
        return cls(
            tuple(WeaponProfile.from_dict(item) for item in data.get("weapons") or ()),
            data.get("summary"),
        )

    @classmethod
    def load(cls, *, compiled_path: Path | None = None) -> WeaponCatalog:
        """加载武器档案；文件不存在时返回空目录，不阻断主线。"""
        target = (
            Path(compiled_path)
            if compiled_path is not None
            else DEFAULT_COMPILED_WEAPONS_PATH
        )
        if not target.is_file():
            return cls(())
        with target.open(encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))

    def __len__(self) -> int:
        return len(self.weapons)

    def __iter__(self) -> Iterator[WeaponProfile]:
        return iter(self.weapons)

    def get(self, key: str) -> WeaponProfile | None:
        """按主键取武器档案。"""
        return self._by_key.get((key or "").lower())

    def summary(self) -> dict[str, Any]:
        """返回武器档案统计摘要。"""
        return {
            "total": len(self.weapons),
            "by_seeker_kind": dict(
                Counter(seeker.kind for weapon in self.weapons for seeker in weapon.seekers)
            ),
            **self._summary,
        }

    def mentions(
        self, text: str
    ) -> list[tuple[WeaponProfile, str, int, int]]:
        """返回原文中全部不重叠的武器型号命中。

        同一位置取最长别名（`AIM-120C-5` 优先于 `AIM-120`）；有歧义的
        别名直接跳过，绝不猜测。

        Returns:
            (武器档案, 命中片段, 起始下标, 结束下标) 列表，按出现顺序。
        """
        spans: list[tuple[int, int, str, WeaponProfile]] = []
        for weapon in self.weapons:
            for term in weapon.search_terms:
                key = term.casefold()
                if len(term) < 3 or key in self._ambiguous_terms:
                    continue
                prefix = r"(?<![0-9A-Za-z])" if term[0].isascii() and term[0].isalnum() else ""
                suffix = r"(?![0-9A-Za-z])" if term[-1].isascii() and term[-1].isalnum() else ""
                pattern = prefix + re.escape(term) + suffix
                for match in re.finditer(pattern, text, re.IGNORECASE):
                    spans.append((match.start(), match.end(), term, weapon))
        spans.sort(key=lambda item: (item[0], -(item[1] - item[0])))
        chosen: list[tuple[WeaponProfile, str, int, int]] = []
        last_end = -1
        for start, end, term, weapon in spans:
            if start < last_end:
                continue
            chosen.append((weapon, term, start, end))
            last_end = end
        return chosen

    def find_mention(self, text: str) -> tuple[WeaponProfile, str] | None:
        """在原文里找最长命中的武器型号；没有命中时返回 None。"""
        hits = self.mentions(text)
        return (hits[0][0], hits[0][1]) if hits else None


@lru_cache(maxsize=1)
def default_catalog() -> PlatformCatalog:
    """返回进程内缓存的默认平台资产库。"""
    return PlatformCatalog.load()


@lru_cache(maxsize=1)
def default_weapon_catalog() -> WeaponCatalog:
    """返回进程内缓存的默认武器档案。"""
    return WeaponCatalog.load()


__all__ = [
    "CORPUS_ALIASES",
    "NON_MODEL_WORDS",
    "PlatformCatalog",
    "WeaponCatalog",
    "default_catalog",
    "default_weapon_catalog",
    "normalize",
]
