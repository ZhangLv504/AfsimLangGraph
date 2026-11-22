"""导弹探针测试：场景生成、追踪脚本注入位置与 PCA 解析。"""

import pytest

from afsim_lg.missile_probe import (
    inject_tracker,
    parse_pca,
    probe_laydown,
    probe_scenario,
)


def test_probe_scenario_only_shooter_is_armed():
    """探针里只有射手挂武器、只带 1 发，否则测不出制导精度。"""
    text = probe_scenario()

    assert "platform_type MISSILE" in text
    # 顶层定义是 `weapon AAM`，平台内实例是 `weapon aam`；只有红方有实例
    assert text.count("weapon aam AAM") == 1
    assert "quantity 1" in text
    assert "reload_inventory" not in text


def test_probe_tracker_is_inside_missile_type():
    """追踪脚本必须落在导弹 platform_type 内，挂在别的平台上量不到导弹航迹。"""
    text = probe_scenario()

    start = text.index("platform_type MISSILE")
    end = text.index("end_platform_type", start)
    assert "PCA_RESULT" in text[start:end]
    assert "execute at_interval_of" in text[start:end]


def test_probe_uses_template_off_boresight():
    """交战脚本里的离轴门限来自模板常量，探针量到的才是当前模板的能力。"""
    from afsim_lg.laydown.render import FIRE_OFF_BORESIGHT_DEG

    assert f"OFF_BORESIGHT = {FIRE_OFF_BORESIGHT_DEG:g}" in probe_scenario()


def test_inject_tracker_rejects_scenario_without_missile():
    """渲染结构变了要直接报错，不能静默产出一份没有采样的工程。"""
    with pytest.raises(ValueError):
        inject_tracker("platform_type RED_AIR WSF_PLATFORM\nend_platform_type\n")


def test_parse_pca_reads_samples():
    """PCA 行是空格分隔的五个字段，缺目标名时也要能解析。"""
    output = "\n".join(
        [
            "PCA_RESULT red_fighter_aam_1 0.618328 130.386 898.552 blue_target",
            "PCA_RESULT red_fighter_aam_2 37.5 144.95 269.5 ",
        ]
    )
    records = parse_pca(output)

    assert [record.missile for record in records] == [
        "red_fighter_aam_1",
        "red_fighter_aam_2",
    ]
    assert records[0].min_range_m == pytest.approx(0.618328)
    assert records[0].at_sec == pytest.approx(130.386)
    assert records[0].max_speed_mps == pytest.approx(898.552)
    assert records[0].target == "blue_target"
    assert records[1].target == ""


def test_probe_laydown_has_unanrmed_target():
    """目标不能挂火力：双方互射时导引头会锁最近的弹，PCA 就没意义了。"""
    laydown = probe_laydown()
    target = next(p for p in laydown.platforms if p.side == "blue")

    assert "aam" not in target.equipment
    assert "sam" not in target.equipment
