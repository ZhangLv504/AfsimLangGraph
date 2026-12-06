"""Wizard 3D 模型视图的离线测试。"""

import json
from pathlib import Path

import pytest

from afsim_lg import wizard_view
from afsim_lg.config import get_settings


def _models_txt() -> Path:
    return get_settings().afsim_home / "resources" / "models" / "models.txt"


pytestmark = pytest.mark.skipif(
    not _models_txt().is_file(), reason="本机缺少 AFSIM 模型清单"
)


MAIN = """platform red_fighter RED_AIR_RC
   side red
end_platform

platform blue_fighter BLUE_AIR_RC
   side blue
end_platform

platform red_unknown RED_UNKNOWN
   side red
end_platform
"""

LAYDOWN = {
    "scenario": "test",
    "duration_sec": 60.0,
    "platforms": [
        {
            "name": "red_fighter",
            "side": "red",
            "role": "fighter",
            "model": "j20",
            "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000.0}],
        },
        {
            "name": "blue_fighter",
            "side": "blue",
            "role": "fighter",
            "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000.0}],
        },
        {
            "name": "red_unknown",
            "side": "red",
            "role": "no_such_role",
            "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 0.0}],
        },
    ],
}


def test_model_icon_uses_real_model_and_role_falls_back():
    view = wizard_view.build_view(MAIN, LAYDOWN, _models_txt())

    by_platform = {item.platform: item for item in view.assignments}
    assert by_platform["red_fighter"].icon == "j20"
    assert by_platform["red_fighter"].source == "model"
    assert not by_platform["red_fighter"].approximate
    assert by_platform["blue_fighter"].icon == "f16"
    assert by_platform["blue_fighter"].source == "role"
    assert by_platform["blue_fighter"].approximate
    assert "red_unknown" in view.skipped
    assert "   icon j20" in view.text
    assert "   icon f16" in view.text
    assert view.approximate == 1


def test_existing_icon_is_not_duplicated():
    main = """platform red_fighter RED_AIR_RC
   icon old_model
   side red
end_platform
"""

    view = wizard_view.build_view(main, LAYDOWN, _models_txt())

    assert "old_model" in view.text
    assert "icon j20" not in view.text
    assert view.assignments == ()


def test_alias_synonym_resolves_to_canonical_model():
    models, aliases = wizard_view.load_model_tokens(str(_models_txt()))

    assert wizard_view.resolve_model_icon("fa18e", models, aliases) == "ea18"
    assert wizard_view.resolve_model_icon("j16", models, aliases) is None


def test_role_icon_table_only_uses_existing_models():
    models, _ = wizard_view.load_model_tokens(str(_models_txt()))

    missing = {
        role: icon
        for role, icon in wizard_view.ROLE_ICONS.items()
        if icon not in models
    }

    assert not missing, f"角色默认模型不存在：{missing}"


def test_every_curated_model_has_a_display_icon():
    from afsim_lg.laydown.platforms import MODELS

    models, aliases = wizard_view.load_model_tokens(str(_models_txt()))
    missing = []
    for model in MODELS:
        icon = wizard_view.resolve_model_icon(model.key, models, aliases)
        if icon is None:
            icon = wizard_view.ROLE_ICONS.get(model.role)
        if icon not in models:
            missing.append((model.key, model.role, icon))

    assert not missing, f"以下机型没有可显示的 3D 模型：{missing}"


def test_write_view_creates_copy_and_sidecar(tmp_path):
    (tmp_path / "main.txt").write_text(MAIN, encoding="utf-8")
    (tmp_path / "laydown.json").write_text(
        json.dumps(LAYDOWN, ensure_ascii=False), encoding="utf-8"
    )

    view = wizard_view.write_view(tmp_path)

    assert view is not None
    wizard_txt = tmp_path / "main.wizard.txt"
    sidecar = tmp_path / "wizard_view.json"
    assert wizard_txt.is_file()
    assert sidecar.is_file()
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    assert data["applied"] == 2
    assert data["approximate"] == 1
    assert "   icon j20" in wizard_txt.read_text(encoding="utf-8")


def test_write_view_returns_none_without_inputs(tmp_path):
    assert wizard_view.write_view(tmp_path) is None
