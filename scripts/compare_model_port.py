"""回放旧模型原始输出，核对 S3 模型端口改造的逐字段等价性。

用法：
    .venv/Scripts/python.exe scripts/compare_model_port.py --record-legacy
    .venv/Scripts/python.exe scripts/compare_model_port.py --baseline <baseline.json>
    .venv/Scripts/python.exe scripts/compare_model_port.py --baseline <baseline.json> --live
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.adapters import models
from afsim_lg.adapters.models import get_gateway
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown import build
from afsim_lg.laydown.schema import Laydown
from afsim_lg.ports.model import ModelGateway, ModelOutputError, ModelProfile
from afsim_lg.regression import CASES


def _differences(expected, actual, path: str = "") -> list[str]:
    if type(expected) is not type(actual):
        return [f"{path or '<root>'}: {type(expected).__name__} != {type(actual).__name__}"]
    if isinstance(expected, dict):
        differences = []
        for key in sorted(set(expected) | set(actual)):
            child = f"{path}.{key}" if path else key
            if key not in expected or key not in actual:
                differences.append(f"{child}: 字段缺失")
            else:
                differences.extend(_differences(expected[key], actual[key], child))
        return differences
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return [f"{path}: 长度 {len(expected)} != {len(actual)}"]
        differences = []
        for index, (left, right) in enumerate(zip(expected, actual)):
            differences.extend(_differences(left, right, f"{path}[{index}]"))
        return differences
    return [] if expected == actual else [f"{path}: {expected!r} != {actual!r}"]


def _output_checks(calls: list[dict]) -> tuple[int, int]:
    json_failures = 0
    schema_failures = 0
    for call in calls:
        try:
            payload = json.loads(call["raw"])
        except json.JSONDecodeError:
            json_failures += 1
            schema_failures += 1
            continue
        if not isinstance(payload, dict):
            schema_failures += 1
            continue
        try:
            Laydown.model_validate(build._sanitize_payload(payload))
        except ValueError:
            schema_failures += 1
    return json_failures, schema_failures


def compare(baseline_path: Path) -> tuple[dict, bool]:
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    cases = baseline.get("cases") or []
    if len(cases) != 12:
        raise ValueError(f"基线必须包含 12 条需求，实际为 {len(cases)} 条")

    results = []
    all_equal = True
    for case in cases:
        gateway = FakeGateway(structured=[call["raw"] for call in case["calls"]])
        spec, spec_error = extract_requirement_spec(case["requirement"])
        if spec_error:
            raise ValueError(spec_error)
        laydown, error = build.parse_laydown(
            case["requirement"], gateway=gateway, spec=spec
        )
        expected = Laydown.model_validate(case["laydown"]).export_v1_subset()
        differences = _differences(expected, laydown.export_v1_subset())
        if case.get("parse_error", "") != error:
            differences.append("parse_error 不一致")
        attempts = len(gateway.structured_calls)
        if attempts != case["attempts"]:
            differences.append(f"attempts: {case['attempts']} != {attempts}")
        json_failures, schema_failures = _output_checks(case["calls"])
        equal = not differences
        all_equal = all_equal and equal
        results.append(
            {
                "name": case["name"],
                "baseline_attempts": case["attempts"],
                "replay_attempts": attempts,
                "baseline_json_failures": case["json_failures"],
                "replay_json_failures": json_failures,
                "baseline_schema_failures": case["schema_failures"],
                "replay_schema_failures": schema_failures,
                "baseline_elapsed_sec": case["elapsed_sec"],
                "equal": equal,
                "differences": differences,
            }
        )
    report = {
        "kind": "model-port-replay",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "baseline": baseline_path.as_posix(),
        "cases": results,
        "all_equal": all_equal,
    }
    return report, all_equal


def record_legacy_baseline(output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    original_chat = models.chat
    results = []
    for case in CASES[:12]:
        calls = []

        def recording_chat(system: str, user: str, **kwargs: Any) -> str:
            raw = original_chat(system, user, **kwargs)
            calls.append({"system": system, "user": user, "raw": raw})
            return raw

        models.chat = recording_chat
        started = time.perf_counter()
        try:
            spec, spec_error = extract_requirement_spec(case["requirement"])
            if spec_error:
                raise ValueError(spec_error)
            laydown, error = build.parse_laydown(
                case["requirement"],
                gateway=models.LegacyGateway(ModelProfile(native_json_schema=False)),
                spec=spec,
            )
            result = {
                "name": case["name"],
                "requirement": case["requirement"],
                "laydown": laydown.model_dump(),
                "parse_error": error,
            }
        except Exception as exc:  # noqa: BLE001 - 单例异常不能中断整批
            result = {
                "name": case["name"],
                "requirement": case["requirement"],
                "laydown": {},
                "parse_error": "",
                "exception": f"{type(exc).__name__}: {exc}",
            }
        finally:
            models.chat = original_chat
        json_failures, schema_failures = _output_checks(calls)
        result.update(
            {
                "attempts": len(calls),
                "json_failures": json_failures,
                "schema_failures": schema_failures,
                "elapsed_sec": round(time.perf_counter() - started, 3),
                "calls": calls,
            }
        )
        results.append(result)
        print(
            f"{case['name']}: attempts={len(calls)} json_failures={json_failures} "
            f"schema_failures={schema_failures} elapsed={result['elapsed_sec']}s",
            flush=True,
        )
    report = {
        "kind": "model-port-legacy-baseline",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "cases": results,
    }
    path = output_dir / "model-port-baseline.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class RecordingGateway:
    """记录真实网关的尝试次数与 JSON/schema 失败次数。"""

    def __init__(self, delegate: ModelGateway):
        self._delegate = delegate
        self.attempts = 0
        self.json_failures = 0
        self.schema_failures = 0
        self.failures: list[dict[str, str]] = []

    @property
    def profile(self) -> ModelProfile:
        return self._delegate.profile

    def structured(self, system: str, user: str, **kwargs: Any) -> dict[str, Any]:
        self.attempts += 1
        try:
            payload = self._delegate.structured(system, user, **kwargs)
        except ModelOutputError as exc:
            if isinstance(exc.validation_error, json.JSONDecodeError):
                self.json_failures += 1
                kind = "json"
            else:
                self.schema_failures += 1
                kind = "schema"
            self.failures.append({"kind": kind, "detail": str(exc)[:500]})
            raise
        try:
            Laydown.model_validate(build._sanitize_payload(payload))
        except ValueError as exc:
            self.schema_failures += 1
            self.failures.append({"kind": "schema", "detail": str(exc)[:500]})
        return payload

    def text(self, system: str, user: str, **kwargs: Any) -> str:
        return self._delegate.text(system, user, **kwargs)


def record_live(baseline_path: Path) -> tuple[dict, bool]:
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    cases = baseline.get("cases") or []
    if len(cases) != 12:
        raise ValueError(f"基线必须包含 12 条需求，实际为 {len(cases)} 条")

    results = []
    completed = True
    selected_gateway = get_gateway()
    native_schema = selected_gateway.profile.native_json_schema
    for case in cases:
        gateway = RecordingGateway(selected_gateway)
        started = time.perf_counter()
        try:
            spec, spec_error = extract_requirement_spec(case["requirement"])
            if spec_error:
                raise ValueError(spec_error)
            laydown, error = build.parse_laydown(
                case["requirement"], gateway=gateway, spec=spec
            )
            actual = laydown.export_v1_subset()
            exception = ""
        except Exception as exc:  # noqa: BLE001 - 单例异常不能中断整批
            actual = {}
            error = ""
            exception = f"{type(exc).__name__}: {exc}"
            completed = False
        differences = _differences(
            Laydown.model_validate(case["laydown"]).export_v1_subset(),
            actual,
        )
        if case.get("parse_error", "") != error:
            differences.append("parse_error 不一致")
        results.append(
            {
                "name": case["name"],
                "attempts": gateway.attempts,
                "json_failures": gateway.json_failures,
                "schema_failures": gateway.schema_failures,
                "failures": gateway.failures,
                "elapsed_sec": round(time.perf_counter() - started, 3),
                "equal_to_baseline": not differences and not exception,
                "differences": differences,
                "exception": exception,
            }
        )
        print(
            f"{case['name']}: attempts={gateway.attempts} "
            f"json_failures={gateway.json_failures} "
            f"schema_failures={gateway.schema_failures} "
            f"elapsed={results[-1]['elapsed_sec']}s",
            flush=True,
        )
    report = {
        "kind": "model-port-live-smoke" if native_schema else "model-port-live-fallback",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "baseline": baseline_path.as_posix(),
        "native_json_schema": native_schema,
        "note": (
            "独立重新采样只验证原生 JSON Schema 可用性，不作为逐字段等价门禁。"
            if native_schema
            else "当前为普通 JSON 或 legacy 回退，本次未验证原生 JSON Schema。"
        ),
        "cases": results,
        "completed": completed,
    }
    return report, completed


def write_live_report(report: dict, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "model-port-live.json"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    title = "S3 原生 JSON Schema 实测" if report["native_json_schema"] else "S3 模型回退模式实测"
    lines = [
        f"# {title}",
        "",
        f"- 12 条全部完成：{report['completed']}",
        f"- 说明：{report['note']}",
        "",
        "| 用例 | 尝试 | JSON 失败 | schema 失败 | 耗时秒 | 与旧采样逐字段一致 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for case in report["cases"]:
        lines.append(
            f"| {case['name']} | {case['attempts']} | {case['json_failures']} | "
            f"{case['schema_failures']} | {case['elapsed_sec']} | "
            f"{'是' if case['equal_to_baseline'] else '否'} |"
        )
    text_path = output_dir / "report-live.md"
    text_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return text_path


def write_report(report: dict, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "model-port-replay.json"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# S3 模型端口回放 A/B",
        "",
        f"- 基线：`{report['baseline']}`",
        f"- 逐字段一致：{report['all_equal']}",
        "- 口径：同一批旧模型原始回复经 FakeGateway 回放，不重新采样。",
        "",
        "| 用例 | 旧尝试 | 新尝试 | 旧 JSON 失败 | 新 JSON 失败 | 旧 schema 失败 | 新 schema 失败 | 一致 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for case in report["cases"]:
        lines.append(
            f"| {case['name']} | {case['baseline_attempts']} | {case['replay_attempts']} | "
            f"{case['baseline_json_failures']} | {case['replay_json_failures']} | "
            f"{case['baseline_schema_failures']} | {case['replay_schema_failures']} | "
            f"{'是' if case['equal'] else '否'} |"
        )
    text_path = output_dir / "report.md"
    text_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return text_path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--record-legacy", action="store_true", help="先记录 12 条旧链路真实采样")
    parser.add_argument("--live", action="store_true", help="额外跑 12 条真实模型 Schema 冒烟")
    args = parser.parse_args()
    settings = get_settings()
    output_dir = args.output_dir
    if output_dir is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output_dir = settings.workspace_root / "nlu" / stamp
    elif not output_dir.is_absolute():
        output_dir = settings.project_root / output_dir

    if args.record_legacy:
        path = record_legacy_baseline(output_dir)
        print(f"旧链路基线：{path}")
        return 0
    if args.baseline is None:
        parser.error("--baseline 与 --record-legacy 必须二选一")
    baseline_path = args.baseline if args.baseline.is_absolute() else PROJECT_ROOT / args.baseline

    if args.live:
        report, completed = record_live(baseline_path.resolve())
        text_path = write_live_report(report, output_dir)
        label = "Schema 冒烟" if report["native_json_schema"] else "回退模式冒烟"
        print(f"{label}全部完成：{completed}；报告：{text_path}")
        return 0 if completed else 1

    report, equal = compare(baseline_path.resolve())
    text_path = write_report(report, output_dir)
    print(f"逐字段一致：{equal}；报告：{text_path}")
    return 0 if equal else 1


if __name__ == "__main__":
    raise SystemExit(main())
