"""全仓库共用的阵营基础常量（零内部依赖，供各架构分层安全导入）。"""

SIDE_WORDS: dict[str, str] = {
    "red": "红方",
    "blue": "蓝方",
    "green": "绿方",
    "white": "白方",
}

# 口语阵营：我方=红方、敌方=蓝方；仅用于抽取匹配，保留 SIDE_WORDS 1-to-1 显示映射
SIDE_ALIASES: dict[str, str] = {
    "我方": "red",
    "敌方": "blue",
}

SIDE_TERMS: dict[str, str] = {
    **{word: side for side, word in SIDE_WORDS.items()},
    **SIDE_ALIASES,
}
