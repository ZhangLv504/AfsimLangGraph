"""需求路由判定的单元测试。"""

from afsim_lg.router import detect_mode


def test_pure_laydown_goes_to_template():
    """只描述部署与装备的需求走模板层。"""
    mode, reason = detect_mode("红方部署 2 架战斗机和 1 个雷达站，蓝方部署 2 架战斗机，配数据链")
    assert mode == "laydown"
    assert "没有时序" in reason


def test_conditional_timing_routes_to_behavior():
    """含条件时序的需求走态势 + 行为片段，不再走自由生成。"""
    for text in (
        "红方雷达发现目标后，随后由战斗机发射导弹",
        "红方先侦察再转火，协同压制蓝方雷达",
        "每隔 30 秒轮换一次值班雷达",
    ):
        mode, _ = detect_mode(text)
        assert mode == "laydown+behavior", text


def test_carrying_missiles_is_still_structure_only():
    """“携带导弹”是态势描述，不需要启动生成链路。"""
    mode, _ = detect_mode("红方 1 架战斗机携带 2 枚空空导弹在空域巡逻")
    assert mode == "laydown"
