from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "speedtest" / "benchmark.py"
SPEC = importlib.util.spec_from_file_location("speedtest_benchmark", MODULE_PATH)
assert SPEC and SPEC.loader
benchmark = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = benchmark
SPEC.loader.exec_module(benchmark)


class CodedError(Exception):
    def __init__(self, code: int):
        super().__init__(f"API error {code}")
        self.code = code


def test_risk_exception_recognizes_codes_and_markers() -> None:
    assert benchmark.is_risk_exception(CodedError(-352))
    assert benchmark.is_risk_exception(RuntimeError("触发验证码"))
    assert not benchmark.is_risk_exception(RuntimeError("connection reset"))


def test_parse_concurrency_sorts_and_deduplicates() -> None:
    assert benchmark.parse_concurrency("4,1,2,2") == [1, 2, 4]


def test_select_samples_repeats_eligible_dynamics() -> None:
    empty = {"id_str": "1", "modules": {"module_stat": {}}}
    active = {
        "id_str": "2",
        "modules": {"module_stat": {"like": {"count": 1}}},
    }
    samples = benchmark.select_samples([empty, active], 3)
    assert [benchmark.dynamic_id(item) for item in samples] == ["2", "2", "2"]
