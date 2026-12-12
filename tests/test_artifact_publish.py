"""运行产物发布的路径安全校验：越界、重名与 Windows 大小写冲突。"""

import pytest

from afsim_lg.application.artifacts import (
    ArtifactPathError,
    publish_files,
    validate_artifact_paths,
)
from afsim_lg.application.generation import run_attempt
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def test_valid_paths_are_normalized_and_written(tmp_path) -> None:
    files = {
        "main.txt": "main\n",
        "components/radar_200km.txt": "sensor X\n",
        "customer\\my_radar.txt": "sensor Y\n",
    }

    names = publish_files(files, tmp_path)

    assert names == ("main.txt", "components/radar_200km.txt", "customer/my_radar.txt")
    assert (tmp_path / "main.txt").read_text(encoding="utf-8") == "main\n"
    assert (tmp_path / "components" / "radar_200km.txt").read_text(
        encoding="utf-8"
    ) == "sensor X\n"
    # 反斜杠按分隔符处理，落到同一个相对路径
    assert (tmp_path / "customer" / "my_radar.txt").read_text(encoding="utf-8") == (
        "sensor Y\n"
    )


@pytest.mark.parametrize(
    "name",
    [
        "/etc/passwd",
        "\\windows\\system32\\x.txt",
        "C:\\runs\\x.txt",
        "C:x.txt",
        "../escape.txt",
        "components/../../escape.txt",
        "components/./../../escape.txt",
        "..",
        ".",
        "",
        "   ",
        "components//radar.txt",
        "components/",
        "bad\x00name.txt",
        "components/CON:x.txt",
    ],
)
def test_rejects_paths_that_escape_or_are_ambiguous(tmp_path, name: str) -> None:
    with pytest.raises(ArtifactPathError):
        validate_artifact_paths({name: "x"}, tmp_path)


def test_rejects_duplicates_after_normalization(tmp_path) -> None:
    # 分隔符不同但落到同一相对路径，规范化后必须判为重名
    with pytest.raises(ArtifactPathError, match="重名"):
        validate_artifact_paths(
            {"components/a.txt": "x", "components\\a.txt": "y"}, tmp_path
        )


def test_rejects_dot_and_empty_segments_instead_of_normalizing(tmp_path) -> None:
    for name in ("components/./a.txt", "components//a.txt", "components/"):
        with pytest.raises(ArtifactPathError, match="非法路径段"):
            validate_artifact_paths({name: "x"}, tmp_path)


def test_rejects_windows_case_collision(tmp_path) -> None:
    with pytest.raises(ArtifactPathError, match="大小写冲突"):
        validate_artifact_paths(
            {"components/Radar.txt": "x", "components/radar.txt": "y"}, tmp_path
        )


def test_rejects_name_that_is_both_file_and_directory(tmp_path) -> None:
    with pytest.raises(ArtifactPathError, match="既是文件又是目录"):
        validate_artifact_paths({"components": "x", "components/a.txt": "y"}, tmp_path)


def test_invalid_input_leaves_no_partial_artifacts(tmp_path) -> None:
    files = {
        "main.txt": "main\n",
        "components/radar.txt": "sensor\n",
        "../escape.txt": "bad\n",
    }

    with pytest.raises(ArtifactPathError):
        publish_files(files, tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_existing_artifacts_are_untouched_when_validation_fails(tmp_path) -> None:
    (tmp_path / "main.txt").write_text("历史产物\n", encoding="utf-8")

    with pytest.raises(ArtifactPathError):
        publish_files({"main.txt": "新产物\n", "../escape.txt": "bad\n"}, tmp_path)

    assert (tmp_path / "main.txt").read_text(encoding="utf-8") == "历史产物\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["main.txt"]


def test_non_string_names_are_rejected(tmp_path) -> None:
    with pytest.raises(ArtifactPathError):
        validate_artifact_paths({1: "x"}, tmp_path)


def test_run_attempt_rejects_escaping_render_output_and_writes_nothing(tmp_path) -> None:
    """经 run_attempt 接线：render_fn 产出越界路径时整轮失败且不留半份产物。"""
    laydown = Laydown(
        scenario="越界产物接线",
        duration_sec=60.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=300)],
            )
        ],
    )

    def _escaping_render(_laydown):
        return {"main.txt": "正文\n", "../escape.txt": "越界\n"}

    with pytest.raises(ArtifactPathError):
        run_attempt(
            laydown,
            "红方 1 架战机巡逻",
            tmp_path,
            False,
            render_fn=_escaping_render,
            omit_behavior=True,
        )

    assert list(tmp_path.iterdir()) == []
    assert not (tmp_path.parent / "escape.txt").exists()
