"""需求路由判定的单元测试。"""

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.router import detect_mode


def _mode(requirement: str) -> tuple[str, str]:
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    return detect_mode(spec)


def test_pure_laydown_goes_to_template():
    """只描述部署与装备的需求走模板层。"""
    mode, reason = _mode("红方部署 2 架战斗机和 1 个雷达站，蓝方部署 2 架战斗机，配数据链")
    assert mode == "laydown"
    assert "没有受控战术" in reason


def test_conditional_timing_without_controlled_tactic_uses_legacy():
    """未映射的行为小句走显式近似兜底。"""
    for text in (
        "红方雷达发现目标后，随后由战斗机发射导弹",
        "红方 1 架战斗机先侦察再转火，协同压制蓝方 1 部雷达",
        "红方 1 架战斗机每隔 30 秒轮换一次值班雷达",
    ):
        mode, reason = _mode(text)
        assert mode == "legacy", text
        assert "未映射行为小句" in reason


def test_carrying_missiles_is_still_structure_only():
    """“携带导弹”是态势描述，不需要启动生成链路。"""
    mode, _ = _mode("红方 1 架战斗机携带 2 枚空空导弹在空域巡逻")
    assert mode == "laydown"


def test_controlled_tactics_use_spec_facts():
    """受控词库与正则识别的战术都进入 Spec 路由。"""
    for text in (
        "红方 1 架战斗机电磁静默接近，仿真 120 秒",
        "蓝方 1 架战斗机进入射程后攻击红方预警机，仿真 120 秒",
        "红方 1 架战斗机发现目标后实施反击，仿真 120 秒",
        "蓝方 1 架战斗机低空突防接近，仿真 120 秒",
    ):
        mode, reason = _mode(text)
        assert mode == "controlled", text
        assert "受控战术词库" in reason


def test_mixed_requirement_prefers_controlled_channel():
    """受控战术存在时，额外残差只影响近似状态，不触发自由片段。"""
    mode, _ = _mode(
        "红方 1 架战斗机电磁静默接近，随后实施未受控机动，仿真 120 秒"
    )
    assert mode == "controlled"


def test_timed_turn_without_behavior_signal_stays_laydown():
    """确定性延时转向不是自由行为片段。"""
    mode, _ = _mode("红方 2 架战斗机朝东飞行，60 秒后转向北，仿真 240 秒")
    assert mode == "laydown"


def test_member_slot_fact_alone_does_not_enable_behavior():
    """长僚槽位是编队事实，不能单独触发行为编译。"""
    mode, _ = _mode("红方 2 架战斗机，其中长机负责指挥，仿真 120 秒")
    assert mode == "laydown"
