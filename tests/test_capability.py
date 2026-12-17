"""需求能力边界扫描的单元测试。"""

import json
from pathlib import Path

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown import build
from afsim_lg.laydown.capability import audit_residual, scan, split_clauses


def test_scan_supported_requirement_has_no_items():
    """当前支持的巡逻/预警机需求不应被误判。"""
    report = scan("红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架预警机在东北方向 100 公里处警戒，仿真 300 秒")
    assert report.items == ()
    assert report.has_org_or_vehicle is False


def test_scan_organization_and_vehicle():
    """合成营只报编制；坦克/步战车已进角色目录，不该再被当成缺口。"""
    report = scan("红方 1 个合成营在 34.1 度北 119.5 度东集结，下辖 3 个连，装备主战坦克 31 辆、步战车 30 辆，仿真 600 秒")
    categories = {(item.status, item.category) for item in report.items}
    assert ("unsupported", "organization") in categories
    assert all(item.category != "ground_vehicle" for item in report.items)
    assert report.has_org_or_vehicle is True
    assert len(report.unsupported) >= 2


def test_scan_satellite_is_supported():
    """卫星/侦察卫星已进角色目录，不能再判不支持。"""
    for requirement in (
        "红方 1 颗侦察卫星在 34 度北 120 度东上空运行，仿真 600 秒",
        "蓝方 2 颗卫星在 500 公里高度运行，倾角 85 度，仿真 300 秒",
    ):
        assert scan(requirement).items == ()
    # 空间站仍不在目录里，必须继续硬拦
    report = scan("红方 1 个空间站在 34 度北 120 度东上空运行，仿真 600 秒")
    assert [item.category for item in report.hard] == ["space"]


def test_scan_patrol_area_is_approximated_not_unsupported():
    """50×30 km 区域是近似表达，不是完全不支持。"""
    report = scan("红方 1 架战斗机在 50×30 公里区域巡逻，仿真 300 秒")
    assert len(report.approximated) == 1
    assert report.approximated[0].category == "patrol_area"
    assert report.unsupported == ()


def test_platform_count_hint_skips_org_and_vehicle():
    """编制/车辆数量不能按平台数统计。"""
    requirement = "红方 1 个合成营在 34.1 度北 119.5 度东集结，下辖 3 个连，装备主战坦克 31 辆、步战车 30 辆，仿真 600 秒"
    assert build._platform_count_hint(requirement) == 0
    assert build._platform_count_hint("红方 4 架战斗机编队飞行，仿真 180 秒") == 4


def test_platform_count_hint_ignores_interval_fenbie():
    """「间隔分别是 20 秒和 40 秒」里的「分别」不是数量作用域，不能跳过核对。"""
    requirement = "红方 6 架战斗机分 3 批进入，间隔分别是 20 秒和 40 秒，仿真 240 秒"
    assert build._platform_count_hint(requirement) == 6
    # 真正按方分配的写法仍然放弃核对
    assert build._platform_count_hint("红方 2 架战斗机，蓝方分别 3 架战斗机") == 0


def test_capability_dict_reports_counts():
    """manifest 用的结构要同时给出明细与计数。"""
    data = scan("红方 1 个空间站在 34 度北 120 度东上空运行").as_dict()
    assert data["unsupported"] == 1
    assert data["approximated"] == 0
    assert data["blocking"] == {"hard": 1, "soft": 0}
    assert data["items"][0]["category"] == "space"
    assert data["items"][0]["blocking"] == "hard"
    assert data["items"][0]["span"][0] >= 0


def test_scan_formation_shape_is_supported():
    """Slice 1：静态初始队形已按几何摆位，不再标近似。"""
    report = scan("红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒")
    assert report.approximated == ()
    assert report.unsupported == ()


def test_scan_formation_holding_is_approximated():
    """飞行中动态保持/跟随长机仍未建模，必须显式标近似。"""
    report = scan("红方 4 架战斗机以楔形编队飞行，间距 5 公里，并在飞行中动态保持队形，仿真 180 秒")
    assert [item.category for item in report.approximated] == ["formation_holding"]
    assert report.unsupported == ()


def test_scan_plain_formation_is_supported():
    """普通“编队飞行 + 间距”是支持的，不能被队形规则误伤。"""
    report = scan("红方 4 架战斗机编队飞行，间距 5 公里，仿真 180 秒")
    assert report.items == ()


def test_scan_negation_is_approximated():
    """雷达/导弹/干扰机的否定已能确定性裁剪，不再标近似。

    目录外装备（声呐）的否定仍然只能“不生成”，继续按近似报告。
    """
    report = scan("红方 2 架战斗机只携带空空导弹、不携带雷达，在 30 度北 120 度东空域巡逻，仿真 180 秒")
    assert report.approximated == ()
    assert report.unsupported == ()

    report = scan("红方 1 艘驱逐舰不携带声呐，仿真 180 秒")
    assert [item.category for item in report.approximated] == ["negation"]


def test_scan_anaphora_is_approximated():
    """真子集行为绑定不建模，仍标近似；“前者/后者”已由顺序指代解掉。"""
    report = scan("红方 3 架战斗机巡逻，其中 2 架负责干扰")
    assert any(item.category == "anaphora" for item in report.approximated)
    report = scan("红方 1 架预警机和 1 架战斗机，前者在后方警戒，后者前出巡逻")
    assert report.approximated == ()


def test_scan_plain_negation_words_not_misjudged():
    """“不需要探测或交战”说的是任务，不是在否定装备，不能误判。"""
    report = scan("生成一个最简单的 AFSIM 场景：蓝方一架飞机在 12000 米高度平飞 90 秒，不需要探测或交战")
    assert report.items == ()


def test_scan_pure_organization_is_soft():
    """纯编制没有构件级缺口，降级生成即可，归软拦。"""
    report = scan("红方 1 个合成营在 34.1 度北 119.5 度东集结，仿真 600 秒")
    assert [item.category for item in report.unsupported] == ["organization"]
    assert [item.category for item in report.soft] == ["organization"]
    assert report.hard == ()
    assert report.as_dict()["blocking"] == {"hard": 0, "soft": 1}


def test_scan_space_orbit_rules_are_conditional():
    """轨道能力按参数齐不齐判定：同步轨道已支持，TLE 要原文，变轨要增量。"""
    # 只写“两行根数”不粘原文：推不出轨道，硬拦
    assert [item.category for item in scan("红方 1 颗卫星携带两行根数在轨运行").hard] == [
        "space_orbit"
    ]
    assert scan("红方 1 颗卫星携带两行根数在轨运行").hard[0].afsim_side == "unknown"
    # 同步轨道已支持（高度与倾角由轨道力学定死）
    assert scan("蓝方 1 颗卫星在地球同步轨道运行").items == ()
    # 只写“变轨”不给时刻与增量：不生成机动段，标近似
    report = scan("红方 1 颗侦察卫星做轨道机动")
    assert [item.category for item in report.approximated] == ["orbit_burn"]
    assert report.hard == ()
    # 粘了两行根数原文：可推算轨道，按支持处理
    tle = (
        "红方 1 颗卫星按两行根数部署\n"
        "1 20580U 90037B   20216.30423610  .00000333  00000-0  92680-5 0  9996\n"
        "2 20580  28.4681 168.2117 0002666 190.3324 294.3699 15.09238375401891"
    )
    assert scan(tle).items == ()


def test_scan_tank_and_ifv_are_supported():
    """坦克与步战车已有角色与直瞄火力构件，不该再判不支持。"""
    report = scan("红方 4 辆主战坦克和 3 辆步战车在 34 度北 119 度东集结，仿真 300 秒")
    assert report.items == ()
    assert report.has_org_or_vehicle is False
    # 数量按平台数核对（4+3），不能被“车辆级装备”跳过
    assert build._platform_count_hint("红方 4 辆主战坦克和 3 辆步战车集结") == 7


def test_scan_rocket_artillery_is_supported():
    """多管火箭炮已进目录：编制仍是软拦，火箭炮本身不再硬拦。"""
    report = scan(
        "红方 1 个炮兵营在 34.1 度北 119.5 度东集结，装备火箭炮 18 辆，仿真 600 秒"
    )
    assert any(item.category == "organization" for item in report.soft)
    assert report.hard == ()
    for requirement in (
        "红方 2 辆火箭炮在 34 度北 119 度东，射程 30 公里，仿真 300 秒",
        "红方 2 辆多管火箭炮射程 8 公里，仿真 300 秒",
    ):
        assert scan(requirement).items == (), requirement
    # 火箭炮射表只覆盖 2–52 km，带外必须硬拦
    for requirement in (
        "红方 2 辆火箭炮射程 1 公里，仿真 300 秒",
        "红方 2 辆火箭炮射程 60 公里，仿真 300 秒",
    ):
        report = scan(requirement)
        assert [item.category for item in report.hard] == ["rocket_range"], requirement


def test_scan_rocket_label_does_not_trigger_tube_range():
    """“火箭炮兵”含“炮兵”，但不能拿管式炮的射程带去判它。"""
    report = scan("红方 2 个火箭炮兵连，射程 20 公里，仿真 300 秒")
    assert all(item.category != "artillery_range" for item in report.items)
    assert all(item.category != "rocket_range" for item in report.items)


def test_scan_tube_artillery_is_supported():
    """管式间瞄火炮（自行火炮/榴弹炮）已进目录，射表带内应放行。"""
    for requirement in (
        "红方 2 辆自行火炮在 34 度北 119 度东，对 20 公里外目标射击，仿真 300 秒",
        "红方 2 辆榴弹炮射程 8 公里，仿真 300 秒",
    ):
        assert scan(requirement).items == (), requirement
    # 射表带外（10.4–16.95 与 >30.7 km）必须硬拦，不能随便挑一张表糊过去
    for requirement in (
        "红方 2 辆自行火炮射程 12 公里，仿真 300 秒",
        "红方 2 辆自行火炮射程 35 公里，仿真 300 秒",
    ):
        report = scan(requirement)
        assert [item.category for item in report.hard] == ["artillery_range"], requirement


def test_scan_carrier_is_supported_but_air_wing_is_approximated():
    """航母平台本身放行；舰载机/甲板作业只能近似，必须显式报告。"""
    assert scan("红方 1 艘航空母舰在 28 度北 125 度东海域巡逻，仿真 300 秒").items == ()
    report = scan("红方 1 艘航母搭载 4 架舰载机，仿真 300 秒")
    assert report.hard == ()
    approximated = [item for item in report.items if item.status == "approximated"]
    assert [item.category for item in approximated] == ["carrier_air_wing"]


def test_scan_arm_is_supported_but_anti_ship_still_blocked():
    """反辐射导弹已支持；反舰/巡航导弹仍在武器硬拦里。"""
    for requirement in (
        "红方 1 架反辐射无人机携带 2 枚反辐射导弹，射程 40 公里，仿真 300 秒",
        "红方 1 架战斗机执行压制防空任务，反辐射导弹 2 枚，仿真 300 秒",
    ):
        assert scan(requirement).items == (), requirement
    report = scan("红方 1 架战斗机携带 2 枚反舰导弹，仿真 300 秒")
    assert [item.category for item in report.hard] == ["weapon_or_sensor"]


def test_scan_tbm_supported_band_and_limits():
    """弹道导弹支持 50–300 km；带外与洲际/中程写法仍硬拦。"""
    assert scan("红方 1 辆战术弹道导弹发射车，射程 300 公里，仿真 600 秒").items == ()
    report = scan("红方 1 辆战术弹道导弹发射车，射程 600 公里，仿真 600 秒")
    assert [item.category for item in report.hard] == ["tbm_range"]
    report = scan("红方 1 枚洲际弹道导弹，仿真 600 秒")
    assert "weapon_or_sensor" in [item.category for item in report.hard]


def test_scan_ground_vehicle_fire_supported_bands():
    """迫击炮/高炮/反坦克导弹不再硬拦，但射程带外仍要拦。"""
    for requirement in (
        "红方 1 门迫击炮在 34 度北 119 度东，射程 3.5 公里，仿真 120 秒",
        "红方 1 辆自行高炮在 34 度北 119 度东，射程 6 公里，仿真 120 秒",
        "红方 1 辆反坦克导弹发射车在 34 度北 119 度东，射程 4 公里，仿真 120 秒",
    ):
        assert scan(requirement).items == (), requirement
    for requirement, category in (
        ("红方 1 门迫击炮射程 20 公里，仿真 120 秒", "mortar_range"),
        ("红方 1 辆自行高炮射程 10 公里，仿真 120 秒", "spaa_range"),
        ("红方 1 辆反坦克导弹发射车射程 20 公里，仿真 120 秒", "atgm_range"),
    ):
        report = scan(requirement)
        assert [item.category for item in report.hard] == [category], requirement


def test_scan_organization_is_conditional():
    """编制：营—连—每连数量可解析时放行，其余写法仍软拦。"""
    assert scan(
        "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，仿真 300 秒"
    ).items == ()
    assert scan("红方 2 个坦克连，每连 3 辆坦克，仿真 300 秒").items == ()
    # 旅/团、没有“每连数量”、按排展开都展开不了，仍走软拦
    for requirement in (
        "红方 1 个合成旅下辖 3 个合成营，每连 3 辆，仿真 300 秒",
        "红方 1 个坦克营在 34 度北 119 度东，仿真 300 秒",
        "红方 2 个坦克连各 3 辆坦克，仿真 300 秒",
    ):
        report = scan(requirement)
        # 一条需求里可能同时出现“合成旅”和“合成营”，条目数不重要，
        # 重要的是全部归编制软拦、没有硬拦
        assert report.soft and all(
            item.category == "organization" for item in report.soft
        ), requirement
        assert report.hard == ()


def test_scan_stage46_target_reports_tactical_approximations():
    """S46-1 靶例完成 FloatGrid 地形遮蔽与 wingman_cover 闭环升级后不再标为近似。"""
    requirement = (
        "红方 2 架战斗机在 30 度北 120 度东空域执行双机巡逻并开启雷达搜索；"
        "蓝方 2 架战斗机从东南方向低空突防接近，进入射程后尝试锁定并攻击红方长机，"
        "红方发现目标后由僚机掩护并实施反击，仿真 240 秒"
    )
    report = scan(requirement)
    assert report.approximated == ()
    assert report.hard == ()


def test_scan_emcon_requires_explicit_exit_trigger():
    """有明确开机触发的 EMCON 走受控编译；无退出条件只能近似为持续静默。"""
    report = scan("红方 1 架战斗机电磁静默接近目标，仿真 120 秒")
    assert [item.category for item in report.approximated] == ["emcon_unbounded"]
    assert scan("红方 1 架战斗机电磁静默接近，10 秒后开启雷达，仿真 120 秒").items == ()
    assert scan("蓝方 1 艘驱逐舰关闭雷达后接近，仿真 120 秒").approximated


def test_scan_cooperative_engagement_is_supported_after_probe_evidence():
    requirement = "红方 1 架战斗机和 1 架预警机实施 A射B导，仿真 120 秒"
    report = scan(requirement)
    assert report.hard == ()
    assert "cooperative_engagement" not in {
        item.category for item in report.approximated
    }


def test_scan_surface_cooperative_engagement_remains_hard_unsupported():
    report = scan("蓝方 2 艘驱逐舰协同制导攻击，仿真 120 秒")
    assert [item.category for item in report.hard] == [
        "cooperative_engagement_domain"
    ]


def test_scan_marks_behavior_fallback_and_controlled_residual():
    fallback = scan(
        "红方 1 个地面雷达站和 1 个指挥所在 34 度北 119 度东组网，"
        "雷达站发现目标后上报给指挥所，仿真 120 秒"
    )
    controlled = scan(
        "红方 1 架战斗机定向目标攻击，随后实施未受控机动，仿真 120 秒"
    )

    assert [item.category for item in fallback.approximated] == ["behavior_fallback"]
    assert [item.category for item in controlled.approximated] == ["behavior_residual"]


def test_scan_dynamic_sead_is_approximated_after_probe_evidence():
    report = scan("红方电子战飞机发现辐射源后实施动态电子压制，仿真 120 秒")
    assert report.hard == ()
    assert report.approximated == ()


def test_scan_terrain_masking_is_approximated():
    """无 DTED 时地形掩蔽/贴地飞行只能近似。"""
    report = scan("红方 1 架战斗机贴地飞行利用地形遮挡接近，仿真 120 秒")
    assert "terrain_masking" in {item.category for item in report.approximated}
    assert report.hard == ()


def test_scan_stage46_table_b_hard_boundaries():
    """表 B 中超边界装备/物理能力必须显式硬拦。"""
    cases = {
        "红方 2 架战斗机进行空中加油，仿真 120 秒": "air_refueling",
        "红方 1 架战斗机抛撒箔条，仿真 120 秒": "countermeasure",
        "红方 1 颗卫星通过星间激光通信，仿真 120 秒": "satcom_relay",
        "红方对蓝方实施网络战，仿真 120 秒": "cyber",
        "红方战斗机在风雨雪条件下起飞，仿真 120 秒": "weather",
        "红方 1 辆补给车实施后勤补给，仿真 120 秒": "logistics",
        "蓝方雷达使用频率捷变，仿真 120 秒": "rf_detail",
        "红方利用城市峡谷隐蔽接近，仿真 120 秒": "terrain_environment",
        "红方开展心理战，仿真 120 秒": "human_behavior",
        "红方 4 架战斗机保持精确六自由度队形，仿真 120 秒": "formation_6dof",
    }
    for requirement, category in cases.items():
        report = scan(requirement)
        assert category in {item.category for item in report.hard}, requirement


def test_scan_tanker_platform_is_not_air_refueling():
    """加油机平台仍受支持；只有“空中加油/受油”行为才硬拦。"""
    assert scan("红方 1 架加油机在 30 度北 120 度东盘旋，仿真 120 秒").items == ()


def test_residual_audit_preserves_source_spans():
    """子句文本必须能按 span 回锚到原文，供后续 SourceRef 使用。"""
    requirement = "红方 2 架战斗机巡逻；蓝方攻击红方长机，僚机掩护并反击，仿真 120 秒"
    clauses = split_clauses(requirement)
    assert clauses
    assert all(requirement[start:end] == clause.text for clause in clauses for start, end in [clause.span])
    audit = audit_residual(requirement)
    assert any("僚机掩护" in clause.text for clause in audit.unmapped)
    assert audit.as_dict()["unmapped"] == len(audit.unmapped)
    positional = split_clauses("红方 1 架预警机在后方警戒；后者前出巡逻")
    assert all(clause.kind != "behavior" for clause in positional)


def test_residual_audit_respects_consumed_spans():
    """Stage 1/2 已消费的子句不得再次报为残差。"""
    requirement = "红方 2 架战斗机巡逻；蓝方攻击红方长机，僚机掩护并反击，仿真 120 秒"
    target = next(clause for clause in split_clauses(requirement) if "僚机掩护" in clause.text)
    audit = audit_residual(requirement, [target.span])
    assert all(clause.text != target.text for clause in audit.unmapped)
    marked = next(clause for clause in audit.clauses if clause.text == target.text)
    assert marked.consumed is True
    assert marked.source == "consumed"


def test_scan_spec_matches_gold_boundary_statuses():
    gold_path = Path(__file__).parent / "nlu" / "gold.json"
    cases = json.loads(gold_path.read_text(encoding="utf-8"))["cases"]
    checked = 0
    for case in cases:
        expected = case["expected_status"]
        if expected not in {"unsupported", "approximated"}:
            continue
        spec, _ = extract_requirement_spec(case["requirement"])
        report = scan(spec)
        if expected == "unsupported":
            assert report.unsupported, case["id"]
        else:
            assert report.approximated, case["id"]
        checked += 1
    # Slice 1：g17/g45/g115 静态队形升 supported（-3），新增动态保持负例（+1）；
    # B-3：g114 显式分连混编营升 supported（-1）；P3-2：g156 三营软拦拒绝（+1）
    assert checked == 31

    upgraded_ids = {
        "g92-bomber-escort",
        "g125-wingman-cover",
        "g134-low-alt-target-variant",
        "g135-dynamic-sead",
        "g142-iads-iff-neutral",
    }
    for case in cases:
        if case["id"] not in upgraded_ids:
            continue
        spec, _ = extract_requirement_spec(case["requirement"])
        report = scan(spec)
        assert report.approximated == (), case["id"]
        assert report.unsupported == (), case["id"]


def test_scan_uses_capability_flags_instead_of_raw_text():
    spec, _ = extract_requirement_spec(
        "红方 1 个空间站在 34 度北 120 度东上空运行，仿真 600 秒"
    )
    expected = scan(spec).as_dict()
    changed_raw = spec.model_copy(update={"raw": "红方 1 架战斗机巡逻"})
    assert scan(changed_raw).as_dict() == expected


def test_capability_extraction_does_not_call_scan(monkeypatch):
    from afsim_lg.laydown import capability

    def fail_scan(_requirement):
        raise AssertionError("能力事实抽取不得反向调用 capability.scan")

    monkeypatch.setattr(capability, "scan", fail_scan)
    spec, error = extract_requirement_spec("红方 1 架战斗机抛撒箔条，仿真 120 秒")
    assert error == ""
    assert [flag.category for flag in spec.capability_flags] == ["countermeasure"]


def test_orbit_burn_explicit_speed_and_ground_intercept_equipment():
    """显式加速变轨参数不判近似；地面防空“拦截”不抽成 aam。"""
    burn_req = "红方 1 颗侦察卫星在第 120 秒沿速度方向加速变轨 180 米/秒，仿真 900 秒"
    burn_spec, _ = extract_requirement_spec(burn_req)
    assert scan(burn_spec).approximated == ()
    assert any(fact.kind == "burn" and fact.value["delta_v_mps"] == 180.0 for fact in burn_spec.orbit)

    sam_req = "红方 1 个红旗-9B防空阵地配备地空导弹在 31.4 度北 120.2 度东拦截蓝方轰炸机，仿真 360 秒"
    sam_spec, _ = extract_requirement_spec(sam_req)
    positive_items = {e.item for e in sam_spec.equipment if e.polarity == "positive"}
    assert "aam" not in positive_items
    assert "fire" in positive_items


def test_p1_waypoint_residual_and_sea_air_coop_capability():
    """#55 显式多点航线不标行为残差；#81 海空 A射B导 不触发纯水面硬拦。"""
    req55 = "红方 2 架运输机在 30.0 度北 118.0 度东起飞，高度 7500 米，速度 360 节，依次飞经 30.5 度北 119.0 度东和 31.2 度北 119.8 度东，前往 31.8 度北 120.5 度东降落域外盘旋，仿真 1200 秒"
    spec55, _ = extract_requirement_spec(req55)
    assert not any(f.kind == "behavior" for f in spec55.residual)
    assert scan(spec55).approximated == ()

    req81 = "红方 1 架空警-500监视，红方 1 艘 052D 驱逐舰协同制导，蓝方 2 架战斗机接近，仿真 360 秒"
    assert scan(req81).hard == ()


def test_scan_stage48_clears_residual_and_covers_new_macros():
    """#050/#094/#095/#096/#100 残差误报与 #075/#085 新增受控战术宏应全数通过扫瞄。"""
    cases = [
        "我方 1 艘 052D型驱逐舰与 1 架 J-20A 在 26.0 度北 122.0 度东海域协同巡逻，敌方 1 艘阿利·伯克级驱逐舰在正东 95 公里外部署，仿真 300 秒。",
        "红方 1 架空警-500预警机在 29.0 度北 121.0 度东警戒，一旦收到目标航迹消息就向红方 2 架歼-16发送引导消息，蓝方 2 架战斗机在正东 80 公里外接近，仿真 300 秒。",
        "蓝方 1 架 RQ-4B 无人机在 27.0 度北 124.0 度东海域上空巡逻，一旦仿真时间超过 120 秒就向蓝方 1 个指挥所发送情报消息，仿真 300 秒。",
        "红方 1 艘 052D型驱逐舰在 26.0 度北 122.5 度东海域搜索，一旦航迹数大于 0 就向红方 1 架空警-600预警机发送目标状态消息，蓝方 1 架 MQ-9 在正东 60 公里外飞行，仿真 300 秒。",
        "红方 1 艘福建舰和 1 架空警-600在 23.0 度北 122.5 度东海域协同巡逻，空警-600一旦发现目标就向福建舰发送敌情消息，蓝方 2 架 F-35C 在正东 90 公里外飞临，仿真 300 秒。",
        "红方 1 架电子战飞机在 28.8 度北 120.5 度东巡逻，蓝方 2 架战斗机从正东 55 公里外接近，红方先探测目标，再实施电子干扰，随后发射空空导弹，仿真 300 秒。",
        "红方 2 架 J-20A 各携带 2 枚空空导弹在 30.2 度北 120.6 度东巡逻，蓝方 2 架 F-35A 在正东 50 公里外接近，每架红方战斗机发现目标后各发射一枚导弹，仿真 240 秒。",
    ]
    for requirement in cases:
        spec, error = extract_requirement_spec(requirement)
        assert error == "", requirement
        report = scan(spec)
        assert report.approximated == (), (requirement, report.approximated)
        assert report.unsupported == (), (requirement, report.unsupported)
