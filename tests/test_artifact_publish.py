"""运行产物发布的路径安全校验：越界、重名与 Windows 大小写冲突。"""

import pytest

from afsim_lg.application.artifacts import (
    ArtifactPathError,
    publish_files,
    validate_artifact_paths,
)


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
