"""需求契约的归一化与降级测试。"""

import pytest
from pydantic import ValidationError

from afsim_lg import SCHEMA_VERSION
from afsim_lg.contract import (
    ScenarioContract,
    fallback_contract,
    guess_duration,
    manifest_schema_version,
)


def test_guess_duration():
    """中文时长应换算成秒。"""
    assert guess_duration("仿真 60 秒后结束") == 60
    assert guess_duration("运行 2 分钟") == 120
    assert guess_duration("持续 1 小时") == 3600
    assert guess_duration("没有时长") is None


def test_contract_normalizes_chinese_fields():
    """中文阵营与事件词应归一化为英文枚举。"""
    contract = ScenarioContract.model_validate(
        {
            "summary": "测试",
            "duration_sec": 60,
            "platforms": [{"side": "蓝方", "domain": "air", "count": 1}],
            "expectations": [
                {"kind": "探测", "actor_side": "红方", "target_side": "蓝方", "min_count": 1}
            ],
        }
    )
    assert contract.platforms[0].side == "blue"
    assert contract.expectations[0].kind == "detect"
    assert contract.expectations[0].actor_side == "red"
    assert contract.expected_sides == {"blue"}
    assert contract.needs_event_evidence is True


def test_fallback_contract_keeps_duration():
    """降级契约仍应从原文提取时长。"""
    contract = fallback_contract("蓝方飞机飞 90 秒", "bad json")
    assert contract.duration_sec == 90
    assert contract.platforms == []
    assert "降级契约" in contract.notes


def test_contract_carries_schema_version_and_is_read_only():
    """契约版本由代码提供，派生后不能再次改写事实字段。"""
    contract = ScenarioContract()

    assert contract.schema_version == SCHEMA_VERSION
    with pytest.raises(ValidationError):
        contract.summary = "改写"


def test_manifest_schema_version_defaults_old_reports_to_v1():
    """旧 manifest 没有版本号时按 v1 读取。"""
    assert manifest_schema_version({}) == 1
    assert manifest_schema_version({"schema_version": 1}) == 1
    assert manifest_schema_version({"schema_version": 2}) == 2


def test_manifest_schema_version_rejects_invalid_values():
    """显式版本号必须是整数，不能把布尔值或字符串当版本。"""
    for value in (True, "1", 1.0, None, 3):
        with pytest.raises(ValueError):
            manifest_schema_version({"schema_version": value})
