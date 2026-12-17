"""行为层片段的校验与合并测试。"""

from afsim_lg.laydown.behavior import (
    BEHAVIOR_SYSTEM,
    check_fragment,
    generate_behavior,
    merge,
    normalize_single_instance_aliases,
)
from afsim_lg.laydown.repair import repair_behavior
from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.schema import PlatformSpec as P
from afsim_lg.laydown.schema import Waypoint as W


def make_laydown() -> Laydown:
    """构造两个平台的部署态，供片段校验使用。"""
    return Laydown(
        duration_sec=60,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                equipment=["radar"],
                route=[W(lat=30.1, lon=120.1, alt_m=8000, speed_kts=400)],
            ),
        ],
    )


def test_fragment_must_edit_known_platform():
    """编辑未声明的平台要被拦下，并给出可用名单。"""
    fragment = "edit platform ghost\n   add processor p WSF_SCRIPT_PROCESSOR\n   end_processor\nend_platform"
    problem = check_fragment(fragment, make_laydown())
    assert "未声明的平台" in problem
    assert "red_fighter" in problem


def test_fragment_must_not_rewrite_project():
    """片段里出现 platform_type / end_time 说明模型又在重写整个工程。"""
    for forbidden in ("platform_type X WSF_PLATFORM", "end_time 60 sec", "event_output"):
        fragment = (
            "edit platform red_fighter\n   add processor p WSF_SCRIPT_PROCESSOR\n"
            f"   end_processor\nend_platform\n{forbidden}"
        )
        assert "不允许重写工程" in check_fragment(fragment, make_laydown()), forbidden


def test_fragment_rejects_nonexistent_api():
    """不存在的平台方法要在落盘前拦掉。"""
    fragment = (
        "edit platform red_fighter\n   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n         if (PLATFORM.Radar(\"radar\").IsTargetDetected())\n"
        "         { }\n      end_on_update\n   end_processor\nend_platform"
    )
    assert "不存在的方法" in check_fragment(fragment, make_laydown())


def test_fragment_rejects_bare_device_commands():
    """edit 块内光杆设备名（模型写出 `radar` 一行）要在落盘前被拦下：
    否则槽位校验全过、到 mission.exe 才报 Unknown command 白耗一轮。"""
    inside_block = (
        "edit platform red_fighter\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      update_interval 1 sec\n"
        "      radar\n"
        "   end_processor\n"
        "end_platform"
    )
    problem = check_fragment(inside_block, make_laydown())
    assert "裸命令" in problem and "radar" in problem

    top_level = (
        "edit platform red_fighter\n"
        "   radar WSF_RADAR_SENSOR\n"
        "end_platform"
    )
    problem = check_fragment(top_level, make_laydown())
    assert "裸命令" in problem and "radar" in problem

    bad_add = (
        "edit platform red_fighter\n"
        "   add banana b WSF_SCRIPT_PROCESSOR\n"
        "   end_processor\n"
        "end_platform"
    )
    problem = check_fragment(bad_add, make_laydown())
    assert "后须跟 mover" in problem


def test_fragment_valid_add_and_script_region_passes():
    """合法 add 组件 + on_update 脚本区内的 Sensor 调用不被裸命令检查误伤。"""
    fragment = (
        "edit platform red_fighter\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      update_interval 1 sec\n"
        "      on_update\n"
        "         if (PLATFORM.Sensor(\"radar\").IsValid()) { }\n"
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    assert check_fragment(fragment, make_laydown()) == ""


def test_fragment_allows_nested_edit_and_top_level_blocks():
    """depth>=1 的合法嵌套 edit（transmitter/mode）不误报白名单，
    顶层 route/aux_data 块与 commander 单行属性放行，深度配对回落正确。"""
    nested = (
        "edit platform red_fighter\n"
        "   edit sensor radar\n"
        "      edit transmitter\n"
        "         power 200 kw\n"
        "      end_transmitter\n"
        "      edit mode default\n"
        "         frame_time 4 sec\n"
        "      end_mode\n"
        "   end_sensor\n"
        "end_platform"
    )
    assert check_fragment(nested, make_laydown()) == ""

    top_blocks = (
        "edit platform red_fighter\n"
        "   route\n"
        "      position 30:00:00.00n 120:00:00.00e altitude 8000 m msl\n"
        "   end_route\n"
        "   aux_data\n"
        '      string note = "x"\n'
        "   end_aux_data\n"
        "   commander red_fighter\n"
        "end_platform"
    )
    assert check_fragment(top_blocks, make_laydown()) == ""


def test_merge_puts_fragment_before_event_output():
    """行为片段要插在 event_output 之前，保持输出段在文件尾部。"""
    main = "platform red_fighter T\n   side red\nend_platform\n\nevent_output\n   file x.evt\nend_event_output\nend_time 60 sec\n"
    fragment = "edit platform red_fighter\n   add processor p WSF_SCRIPT_PROCESSOR\n   end_processor\nend_platform"
    merged = merge(main, fragment)
    assert merged.index("edit platform red_fighter") < merged.index("event_output")
    # end_event_output 里也含 event_output 字样，这里只数真正的块起始
    assert merged.count("\nevent_output") == 1


def test_multi_platform_base_name_is_rejected():
    """count>1 时工程里只有带序号的实例，base name 必须在落盘前拦下。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_pair",
                side="red",
                domain="air",
                count=2,
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    fragment = (
        "edit platform red_pair\n   add processor p WSF_SCRIPT_PROCESSOR\n"
        "   end_processor\nend_platform"
    )
    assert "未声明的平台" in check_fragment(fragment, laydown)
    # 真实实例名要放行
    assert check_fragment(fragment.replace("red_pair", "red_pair_2"), laydown) == ""


def test_whitelist_accepts_documented_platform_methods():
    """文档里存在的 PLATFORM 方法不能被误拦。"""
    fragment = (
        "edit platform red_fighter\n   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        "         if (PLATFORM.MasterTrackList().TrackCount() > 0)\n"
        "         {\n"
        "            WsfTrack trk = PLATFORM.MasterTrackList().TrackEntry(0);\n"
        "            WsfWeapon w = PLATFORM.Weapon(\"aam\");\n"
        "            double r = PLATFORM.SlantRangeTo(PLATFORM);\n"
        "            w.CueToTarget(trk);\n"
        "            w.Fire(trk);\n"
        "         }\n"
        "      end_on_update\n   end_processor\nend_platform"
    )
    assert check_fragment(fragment, make_laydown()) == ""


def test_behavior_prompt_uses_documented_comm_api():
    assert 'PLATFORM.Comm("datalink")' in BEHAVIOR_SYSTEM
    assert "tx.SendMessage(msg, rx)" in BEHAVIOR_SYSTEM
    assert "不要编辑接收平台" in BEHAVIOR_SYSTEM
    assert "禁止使用 SendData" in BEHAVIOR_SYSTEM


def test_comm_rejects_receive_message_method():
    fragment = (
        "edit platform red_fighter\n   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        "         WsfComm rx = PLATFORM.Comm(\"comm\");\n"
        "         rx.ReceiveMessage();\n"
        "      end_on_update\n"
        "   end_processor\nend_platform"
    )

    assert "WsfComm 上不存在" in check_fragment(fragment, make_laydown())


def test_whitelist_blocks_invented_platform_methods():
    """模型编造的方法名要被白名单拦下。"""
    for bad in ("Radar(\"radar\")", "DistanceTo(\"x\")", "SendData(\"a\", \"b\")"):
        fragment = (
            "edit platform red_fighter\n   add processor p WSF_SCRIPT_PROCESSOR\n"
            f"      on_update\n         PLATFORM.{bad};\n      end_on_update\n"
            "   end_processor\nend_platform"
        )
        assert "不存在的方法" in check_fragment(fragment, make_laydown()), bad


class _FixedGateway:
    """固定返回片段并记录调用次数的假网关。"""

    def __init__(self, reply: str):
        self.reply = reply
        self.calls = 0

    def text(self, system: str, prompt: str) -> str:
        self.calls += 1
        return self.reply


def _alias_fragment(platform: str = "red_fighter_1") -> str:
    return (
        f"edit platform {platform}\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        f'         WsfPlatform p = WsfSimulation.FindPlatform("{platform}");\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )


def test_single_instance_alias_normalized_for_generation_and_repair(monkeypatch):
    """单实例 X 被写成 X_1 时定向纠偏；直接 check_fragment 仍严格拒绝并给提示。"""
    laydown = make_laydown()
    raw = _alias_fragment("red_fighter_1")
    problem = check_fragment(raw, laydown)
    assert "未声明的平台" in problem
    assert "单实例平台 red_fighter" in problem and "_1" in problem

    normalized, applied = normalize_single_instance_aliases(raw, laydown)
    assert applied == [("red_fighter_1", "red_fighter")]
    assert "edit platform red_fighter\n" in normalized
    assert 'FindPlatform("red_fighter")' in normalized
    assert check_fragment(normalized, laydown) == ""

    # 单引号 FindPlatform 同样只做精确替换
    single_quote = raw.replace('"red_fighter_1"', "'red_fighter_1'")
    normalized_single, _ = normalize_single_instance_aliases(single_quote, laydown)
    assert "FindPlatform('red_fighter')" in normalized_single

    monkeypatch.setattr("afsim_lg.laydown.behavior._reference_hits", lambda _req: "")
    gateway = _FixedGateway(raw)
    text, error = generate_behavior("红方战斗机巡逻", laydown, gateway=gateway)
    assert error == ""
    assert gateway.calls == 1
    assert "edit platform red_fighter\n" in text
    assert 'FindPlatform("red_fighter")' in text

    monkeypatch.setattr("afsim_lg.laydown.repair._behavior_error_refs", lambda _brief: "")
    repair_gateway = _FixedGateway(raw)
    fixed, repair_error = repair_behavior(
        "红方战斗机巡逻",
        laydown,
        raw,
        "编辑了未声明的平台：red_fighter_1；可用：red_fighter",
        gateway=repair_gateway,
    )
    assert repair_error == ""
    assert repair_gateway.calls == 1
    assert "edit platform red_fighter\n" in fixed


def test_single_instance_alias_never_touches_multi_instance_or_unknown():
    """多实例平台、真正未命名平台与普通变量/字符串不得被纠偏。"""
    single = make_laydown()
    # 单实例写 _2 / 真正未声明平台仍严格拒绝且不改写
    for bad in ("red_fighter_2", "ghost_1"):
        raw = _alias_fragment(bad)
        normalized, applied = normalize_single_instance_aliases(raw, single)
        assert normalized == raw and applied == []
        assert "未声明的平台" in check_fragment(raw, single)

    # 多实例平台：真实实例 _1 放行，基名与超界 _3 拒绝；归一化完全不介入
    multi = Laydown(
        platforms=[
            P(
                name="red_pair",
                side="red",
                domain="air",
                count=2,
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    valid = _alias_fragment("red_pair_1")
    normalized, applied = normalize_single_instance_aliases(valid, multi)
    assert normalized == valid and applied == []
    assert check_fragment(valid, multi) == ""
    base = valid.replace("red_pair_1", "red_pair")
    assert "未声明的平台" in check_fragment(base, multi)
    beyond = valid.replace("red_pair_1", "red_pair_3")
    normalized_beyond, applied_beyond = normalize_single_instance_aliases(beyond, multi)
    assert normalized_beyond == beyond and applied_beyond == []
    assert "未声明的平台" in check_fragment(beyond, multi)

    # 普通字符串与变量名不被误改
    body = (
        "edit platform red_fighter_1\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         WsfPlatform p = WsfSimulation.FindPlatform("red_fighter_1");\n'
        '         writeln("red_fighter_1", red_fighter_1);\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    normalized_body, _ = normalize_single_instance_aliases(body, single)
    assert 'writeln("red_fighter_1", red_fighter_1);' in normalized_body
    assert normalized_body.count("red_fighter_1") == 2
