"""固定回归输入的渲染、静态检查、契约与确定性检查快照。"""

import json
from pathlib import Path

import pytest

from scripts.update_golden import build_snapshot

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = ROOT / "tests" / "golden"
CASES = json.loads((GOLDEN_DIR / "cases.json").read_text(encoding="utf-8"))
SNAPSHOTS = json.loads((GOLDEN_DIR / "snapshots.json").read_text(encoding="utf-8"))[
    "cases"
]

pytestmark = pytest.mark.golden


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_render_snapshot(case):
    actual = build_snapshot(case)
    expected = SNAPSHOTS[case["name"]]

    actual_bytes = {name: text.encode("utf-8") for name, text in actual["files"].items()}
    expected_bytes = {
        name: text.encode("utf-8") for name, text in expected["files"].items()
    }
    assert actual_bytes == expected_bytes
    assert actual["statics"] == expected["statics"] == []
    assert actual["contract"] == expected["contract"]
    assert actual["checks"] == expected["checks"]


def test_fixture_set_matches_cases():
    expected = {f"{case['name']}.json" for case in CASES}
    expected.update(
        case["behavior_fixture"] for case in CASES if case.get("behavior_fixture")
    )
    assert {path.name for path in (GOLDEN_DIR / "fixtures").iterdir()} == expected


def test_snapshot_set_matches_cases():
    assert set(SNAPSHOTS) == {case["name"] for case in CASES}
    assert len(CASES) == 23
