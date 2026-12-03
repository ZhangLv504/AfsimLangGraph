"""NLU 评估结果判定测试。"""

from scripts.eval_nlu import _case_ok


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
