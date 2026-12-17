"""NLU 评估结果判定测试。"""

from scripts.eval_nlu import _aggregate, _case_ok
from scripts.merge_nlu_reports import _summary


def test_expected_passed_requires_passed_mission_and_all_checks():
    result = {
        "status": "passed",
        "mission_ok": True,
        "checks": [{"kind": "entities", "ok": True}, {"kind": "positions", "ok": True}],
    }
    assert _case_ok({"expected_status": "passed"}, result) is True

    assert _case_ok({"expected_status": "passed"}, {**result, "status": "failed"}) is False
    assert _case_ok({"expected_status": "passed"}, {**result, "mission_ok": False}) is False
    missing_mission = {key: value for key, value in result.items() if key != "mission_ok"}
    assert _case_ok({"expected_status": "passed"}, missing_mission) is False
    bad_check = {
        **result,
        "checks": [{"kind": "entities", "ok": True}, {"kind": "positions", "ok": False}],
    }
    assert _case_ok({"expected_status": "passed"}, bad_check) is False
    # 不得退化成 approximated / unsupported 分支
    assert _case_ok({"expected_status": "passed"}, {**result, "status": "approximated"}) is False
    assert _case_ok({"expected_status": "passed"}, {**result, "status": "unsupported"}) is False


def test_merge_summary_matches_aggregate_with_passed_cases():
    cases = [
        {
            "id": "p1",
            "expected_status": "passed",
            "status": "passed",
            "mission_ok": True,
            "checks": [{"kind": "entities", "ok": True}],
            "repeat": 2,
            "passes": 2,
            "pass_at_k": True,
            "case_ok": True,
        },
        {
            "id": "s1",
            "expected_status": "supported",
            "status": "passed",
            "mission_ok": True,
            "checks": [{"kind": "entities", "ok": True}],
            "repeat": 1,
            "passes": 1,
            "pass_at_k": True,
            "case_ok": True,
        },
        {
            "id": "a1",
            "expected_status": "approximated",
            "status": "approximated",
            "mission_ok": True,
            "approximation_reported": True,
            "checks": [{"kind": "entities", "ok": True}],
            "repeat": 1,
            "passes": 1,
            "pass_at_k": True,
            "case_ok": True,
        },
        {
            "id": "u1",
            "expected_status": "unsupported",
            "status": "unsupported",
            "mission_ok": False,
            "unsupported_reported": True,
            "silent_unsupported": False,
            "checks": [],
            "repeat": 1,
            "passes": 1,
            "pass_at_k": True,
            "case_ok": True,
        },
    ]
    summary = _aggregate(cases)
    assert summary["passed_cases"] == 1
    assert summary["passed_cases_passed"] == 1
    assert summary["passed_cases_passed_at_k"] == 1
    assert summary["supported_cases"] == 1
    assert summary["unsupported_cases"] == 1
    assert summary["unsupported_cases_silently_passed"] == 0
    assert summary["failed_at_k"] == []
    # 镜像汇总脚本必须与 eval_nlu._aggregate 同口径
    assert _summary(cases) == summary

    failed_passed = {**cases[0], "pass_at_k": False, "case_ok": False, "passes": 0}
    failed_summary = _aggregate([failed_passed])
    assert failed_summary["passed_cases"] == 1
    assert failed_summary["passed_cases_passed"] == 0
    assert failed_summary["passed_cases_passed_at_k"] == 0
    assert failed_summary["failed_at_k"] == ["p1"]
    assert _summary([failed_passed]) == failed_summary


def test_approximated_case_requires_successful_behavior_channel():
    for status in ("approximated", "failed"):
        result = {
            "status": status,
            "mission_ok": True,
            "approximation_reported": True,
            "behavior_error": "",
            "behavior_checks_ok": True,
        }

        assert _case_ok({"expected_status": "approximated"}, result) is True


def test_approximated_case_does_not_hide_behavior_failure():
    result = {
        "status": "failed",
        "mission_ok": True,
        "approximation_reported": True,
        "behavior_error": "",
        "behavior_checks_ok": False,
    }

    assert _case_ok({"expected_status": "approximated"}, result) is False
    result["behavior_checks_ok"] = True
    result["behavior_error"] = "fragment rejected"
    assert _case_ok({"expected_status": "approximated"}, result) is False


def test_supported_case_still_requires_passed_status():
    result = {"status": "failed", "checks": []}

    assert _case_ok({"expected_status": "supported"}, result) is False
    result["status"] = "passed"
    assert _case_ok({"expected_status": "supported"}, result) is True
