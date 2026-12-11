# 阶段 47：DMS 坐标抽取与坐标优先

## 目标

1. 需求里的度分秒坐标能被需求事实层解析，而不是只靠模型自己换算；
2. 坐标解析在需求事实、落位、补平台、填缺失位置四处共用同一套逻辑；
3. 交战双方都给出明确坐标时，按“坐标优先”跳过交战几何归一化，不再为了“保证交战”静默挪位置或改航向。

## 支持范围

### DMS 写法

- 中文 DMS：`北纬 30 度 15 分 00 秒、东经 120 度 00 分 00 秒`
- 符号 DMS：`30°15'00"N 120°00'00"E`
- 冒号 DMS：`30:15:00N 120:00:00E`
- 原有十进制度：`30 度北 120 度东`
- DMS 必须带“分”；裸写 `北纬 35 度 东经 120 度` 仍按区域写法处理，避免改变既有区域语义。

### 坐标优先

- 交战双方（attacker / target）都有明确点坐标事实时，跳过 `_apply_engagement_geometry_core`；
- 不移动目标位置，不强制改成迎面航向；
- 写 `auto_notes`：`双方均有明确坐标（red/blue），跳过交战几何归一化`；
- 是否能探测、发射、命中交给验收如实报告，不静默成功。

## 改动

### 坐标解析

- 新增 `afsim_lg/domain/requirement/coords.py`：
  - `DeclaredPoint`：lat/lon、原文字符区间、来源类型；
  - `iter_declared_points()`：统一解析十进制度、中文 DMS、符号 DMS、冒号 DMS；
  - 拒绝非法的分/秒（≥60）与超范围度数，重叠写法按首次出现保留。
- `afsim_lg/domain/requirement/raw.py`：`_apply_declared_positions()` 改走共享解析。
- `afsim_lg/domain/requirement/extract_scene.py`：`PositionFact` 匹配改走共享解析；DMS 来源写 `dms_cjk` / `dms_symbol` / `dms_colon`。
- `afsim_lg/domain/rules/geometry.py`：
  - `_add_declared_platform`、`_complete_declared_units`、`_apply_declared_positions` 改走共享解析；
  - `_apply_engagement_geometry_core` 增加 `explicit_position_sides` 参数；
  - Spec 与 legacy 两条入口都传入明确坐标阵营集合。

### 测试与语料

- 新增 `tests/test_coords.py`：6 条，覆盖十进制度、三种 DMS、事实抽取、落位、非法分钟。
- `tests/test_laydown.py`：新增参数化测试，同时覆盖 Spec 与 legacy 两条交战几何入口。
- `测试想定.md`：P0 22 条、标准 32 条、标准 + 自由片段 17 条，共 71 条；每组含 2 条 DMS 想定。

## 验证

### 自动化

- 全量 `pytest -q`：**897 passed**。
- import-linter：**4 kept / 0 broken**。
- `测试想定.md` 71 条静态校验：**issues=0**；P0 全部 `laydown` 且预检零违规，标准无 `legacy`，自由片段组全部 `legacy`。

### 真实引擎 smoke

度分秒标准场景：

```text
红方：北纬 30 度 15 分 00 秒、东经 120 度 00 分 00 秒
蓝方：北纬 30 度 30 分 00 秒、东经 120 度 30 分 00 秒
红方发现目标后开火，仿真 300 秒
```

结果：

- `status=passed`、`mission.ok=true`；
- 最终位置严格保持 `30.25N/120.0E` 与 `30.5N/120.5E`；
- `auto_notes` 出现“跳过交战几何归一化”；
- 说明坐标优先后仍能在 80 km AAM 包线内完成交战。

## 边界

- 坐标优先只跳过**交战几何**；显式“相距 X 公里”、相对部署、巡逻闭环等既有归一化仍按各自事实执行。
- 只有一方有坐标或双方都没坐标时，继续保持原有交战几何归一化。
- 坐标优先不保证交战一定发生；距离过远或几何不合适时，验收会如实失败。
- DMS 只解析绝对坐标；区域、相对方位、卫星星下点写法不变。
- 未新增 gold、未改 L2 快照、未改能力边界。

## 回滚

- 回滚点：`16bd30fb`（P0 阶段文档提交）。
- 实现提交：`822eb491`。
- 单提交 revert 即可移除 DMS 共享解析、坐标优先守卫、新增测试与 `测试想定.md`；既有十进制度行为不受影响。

## 提交

- 实现：`822eb491` `feat(阶段47): 支持DMS坐标并按坐标优先跳过交战归一化`
- 文档：本文件
