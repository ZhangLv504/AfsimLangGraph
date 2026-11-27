# 阶段 45：GUI 第一切片

## 目标

提供 PySide6 原生 Windows 界面，让用户输入需求、选择“部署态 / 部署态 + 行为片段”、发送到既有部署链路并查看正式结果。

## 改动

- 新增可选依赖 `gui = ["PySide6>=6.6"]` 与启动入口 `afsim-lg-gui`。
- 新增 `afsim_lg/ui.py`：
  - `DeployWorker` 在后台线程调用 `deploy()`；
  - 模式按钮、多行输入、发送/清空、 indeterminate 进度条；
  - 结果摘要与检查项两个页签；
  - 显示平台、阵营、mission、事件证据、尝试轮数、运行目录和 manifest；
  - 支持打开产物目录，运行中禁止关闭窗口。
- 新增 `tests/test_ui_app.py`：发送参数、行为模式、空输入、异常恢复、运行期间响应。
- 新增无 PySide6 时的核心入口导入门禁。

## 验证

- 全量 `pytest -q`：**399 passed**（L1 371 / L2 24 / engine 4）。
- import-linter：**2 kept / 0 broken**。
- 黄金快照：**22 份一致**。
- 离屏真实端到端：选择“部署态 + 行为片段”，真实 Ollama + AFSIM 返回 `passed`，界面显示 **22 项检查**。
- 原生 Windows 截图核对：中文、模式按钮、摘要页与检查项页均正常。
- 截图证据：`workspace/tmp/gui-first-slice-native.png`、`workspace/tmp/gui-first-slice-checks.png`。

## 后续修复：火力词表一致性

- 现象：需求含“攻击/反击”时，`apply_fire_equipment` 会补齐 `aam`，但装备验收词表不认“攻击/反击”，导致部署态与行为模式都报“装备超出需求”。
- 修复：`FIRE_WORDS` 与 `EQUIPMENT_TERMS["aam"/"sam"]` 对齐，统一接受“攻击、反击、开火”等火力语义；未要求火力的巡逻场景仍会拦截 `aam`。火力补齐按各小句归属分别处理，蓝方攻击、红方反击时双方都挂弹；修复上下文改用 `model_dump()`，避免 `Waypoint` 无法 JSON 序列化。
- 验证：原双机巡逻需求在部署态与直接行为模式下均 `passed`，红蓝双方均挂 `aam`；新增 6 条回归测试，全量 **399 passed**，幂等 **792/792**，import-linter **2/2**。
- L3：`20261128-012900-fire-repair-retry` 完整回归 **24/24**，241.2 s，平均 attempts **1.0**。此前 `laydown-ground-fire` 的命中/毁伤波动在单例与完整重跑中均消失。
- 提交：- 提交：`f797ae73`

## 边界

- GUI 只调用既有 `deploy()`，不复制模型、渲染、仿真、验收或修复逻辑。
- 结果以 `deploy()` 返回的 manifest 同源字典为准，不在界面内重新计算。
- 首片不支持流式 token、取消/队列、历史数据库、蓝图客户覆盖、完整 JSON/文件预览和安装包。
- 未安装 PySide6 时，CLI 与核心功能不受影响。

## 回退

删除 `afsim_lg/ui.py`、GUI 测试、`afsim-lg-gui` 入口和 `gui` 可选依赖即可；核心链路无需回退。

## 提交

- 提交：`0b9a9e81`
