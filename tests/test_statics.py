"""静态 platform_type 引用检查的单元测试。"""

from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_platform_types,
)


def test_reports_missing_type():
    """引用未定义类型时给出文件名与行号。"""
    files = {"main.txt": "platform p1 MISSING\n   side blue\nend_platform\n"}
    assert check_platform_types(files) == [
        "Could not find platform_type MISSING @ 'main.txt', line 1"
    ]


def test_accepts_definition_after_use():
    """实测 AFSIM 允许后定义，检查只要求存在定义。"""
    files = {
        "main.txt": (
            "platform p1 LATE\n   side blue\nend_platform\n"
            "platform_type LATE WSF_PLATFORM\n   side blue\nend_platform_type\n"
        )
    }
    assert check_platform_types(files) == []


def test_accepts_builtin_and_cross_file_definition():
    """WSF_ 内置类型和另一文件中的定义都应通过。"""
    files = {
        "main.txt": (
            "platform p1 WSF_PLATFORM\n   side blue\nend_platform\n"
            "platform p2 CUSTOM\n   side blue\nend_platform\n"
        ),
        "setup.txt": "platform_type CUSTOM WSF_PLATFORM\n   side red\nend_platform_type\n",
    }
    assert check_platform_types(files) == []


def test_ignores_comments_scripts_and_references():
    """注释、script/execute 区域和块内 platform 引用不参与检查。"""
    files = {
        "main.txt": (
            "/* platform p1 GHOST */\n"
            "// platform p2 GHOST2\n"
            "script void Foo()\n"
            "   platform p3 GHOST3\n"
            "end_script\n"
            "platform real WSF_PLATFORM\n"
            "   processor proc\n"
            "      platform real\n"
            "   end_processor\n"
            "end_platform\n"
        )
    }
    assert check_platform_types(files) == []

def test_builtin_typo_suggests_correct_name():
    """拼错的内置类型给出正确拼写，让修复轮一次改对。"""
    files = {"main.txt": "platform_type F WSF_PLATFORM\n   sensor r WSF_RADAR_SENOR\n   end_sensor\nend_platform_type\n"}
    errors = check_builtin_types(files)
    assert len(errors) == 1
    assert "WSF_RADAR_SENOR" in errors[0]
    assert "WSF_RADAR_SENSOR" in errors[0]


def test_builtin_type_used_in_wrong_context():
    """mover 类型写到 sensor 行时报错并说明实际类别。"""
    files = {"main.txt": "platform_type F WSF_PLATFORM\n   sensor r WSF_AIR_MOVER\n   end_sensor\nend_platform_type\n"}
    errors = check_builtin_types(files)
    assert len(errors) == 1
    assert "WSF_AIR_MOVER 是 mover" in errors[0]


def test_builtin_types_accept_valid_usage():
    """各类组件的合法内置类型都不触发检查。"""
    files = {
        "main.txt": (
            "platform_type F WSF_PLATFORM\n"
            "   mover WSF_AIR_MOVER\n   end_mover\n"
            "   sensor r WSF_RADAR_SENSOR\n   end_sensor\n"
            "   weapon a WSF_EXPLICIT_WEAPON\n   end_weapon\n"
            "   processor p WSF_SCRIPT_PROCESSOR\n   end_processor\n"
            "end_platform_type\n"
        )
    }
    assert check_builtin_types(files) == []


def test_builtin_type_without_context_rule_is_accepted():
    """官方存在但没有可靠类别依据的类型只查存在性，不做类别判定。"""
    files = {"main.txt": "platform_type F WSF_PLATFORM\n   weapon a WSF_AGILITY_EFFECT\n   end_weapon\nend_platform_type\n"}
    assert check_builtin_types(files) == []


def test_builtin_check_ignores_trailing_comment():
    """行尾注释里的类型名不参与检查。"""
    files = {"main.txt": "platform_type F WSF_PLATFORM\n   mover WSF_AIR_MOVER   # 不是 WSF_FAKE_MOVER\n   end_mover\nend_platform_type\n"}
    assert check_builtin_types(files) == []


def test_component_reference_without_definition():
    """引用了未定义的 weapon/comm 类型时，在编译前就报出来。"""
    files = {
        "main.txt": (
            "platform_type F WSF_PLATFORM\n"
            "   weapon jammer JAMMER\n   end_weapon\n"
            "   comm datalink BASIC_COMM\n   end_comm\n"
            "   sensor ok WSF_RADAR_SENSOR\n   end_sensor\n"
            "end_platform_type\n"
        )
    }
    errors = check_component_types(files)
    assert len(errors) == 2
    assert "Could not find weapon type JAMMER" in errors[0]
    assert "Could not find comm type BASIC_COMM" in errors[1]


def test_component_reference_with_definition_across_files():
    """定义写在另一个文件里也算满足。"""
    files = {
        "main.txt": "platform_type F WSF_PLATFORM\n   weapon aam AAM_IR\n   end_weapon\nend_platform_type\n",
        "setup.txt": "weapon AAM_IR WSF_EXPLICIT_WEAPON\nend_weapon\n",
    }
    assert check_component_types(files) == []


def test_component_add_mount_reference_without_definition():
    """edit 块里的 `add comm` 挂载同样要查类型定义（行为片段的标准写法）。"""
    files = {
        "main.txt": (
            "edit platform red_awacs\n"
            "   add comm coop_wpn COOP_COMM\n"
            "   end_comm\n"
            "end_platform\n"
        )
    }
    errors = check_component_types(files)
    assert errors == ["Could not find comm type COOP_COMM @ 'main.txt', line 2"]


def test_component_add_mount_reference_with_definition():
    """add 挂载引用的类型有顶格定义时不报错。"""
    files = {
        "main.txt": (
            "comm COOP_COMM WSF_COMM_TRANSCEIVER\nend_comm\n"
            "edit platform red_awacs\n"
            "   add comm coop_wpn COOP_COMM\n"
            "   end_comm\n"
            "   add processor tactic_x WSF_SCRIPT_PROCESSOR\n"
            "   end_processor\n"
            "end_platform\n"
        )
    }
    assert check_component_types(files) == []
