from types import SimpleNamespace

import numpy as np
import pytest

from src.contract import check_detections
from src.evaluate import flatten_eval, metrics_at_threshold
from src.gates import evaluate_gates, gate_metrics

GATES = {
    "min_recall": {"fire": 0.80, "smoke": 0.70},
    "min_precision": {"fire": 0.60},
    "min_map50": 0.60,
    "max_regression": 0.02,
    "max_latency_p95_ms": 250,
}
LATENCY = {"p95_ms": 120.0, "device": "cpu"}


def report(fire_recall=0.9, smoke_recall=0.8, fire_precision=0.7, map50=0.7) -> dict:
    ap = {"ap50": 0.7, "ap50_95": 0.4}
    return {
        "map50": map50,
        "map50_95": 0.4,
        "classes": {
            "fire": {"recall": fire_recall, "precision": fire_precision, **ap},
            "smoke": {"recall": smoke_recall, "precision": 0.7, **ap},
        },
    }


def failed(checks: list[dict]) -> list[str]:
    return [check["name"] for check in checks if not check["passed"]]


def test_good_model_passes() -> None:
    assert failed(evaluate_gates(GATES, report(), LATENCY, champion=None)) == []


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"fire_recall": 0.5}, "recall.fire"),
        ({"smoke_recall": 0.6}, "recall.smoke"),
        ({"fire_precision": 0.3}, "precision.fire"),
        ({"map50": 0.4}, "map50"),
    ],
)
def test_bad_accuracy_is_rejected(kwargs: dict, expected: str) -> None:
    assert expected in failed(evaluate_gates(GATES, report(**kwargs), LATENCY, None))


def test_slow_model_is_rejected() -> None:
    slow = {"p95_ms": 900.0, "device": "cpu"}
    assert failed(evaluate_gates(GATES, report(), slow, None)) == ["latency.p95_ms"]


def test_regression_against_champion_is_rejected() -> None:
    champion = gate_metrics(report(fire_recall=0.95))
    checks = evaluate_gates(GATES, report(fire_recall=0.90), LATENCY, champion)
    assert failed(checks) == ["regression.fire_recall"]


def test_small_drop_within_tolerance_passes() -> None:
    champion = gate_metrics(report(fire_recall=0.91))
    assert failed(evaluate_gates(GATES, report(fire_recall=0.90), LATENCY, champion)) == []


def test_flatten_eval_keys() -> None:
    flat = flatten_eval(report())
    per_class = {
        f"{c}_{k}" for c in ("fire", "smoke") for k in ("precision", "recall", "ap50", "ap50_95")
    }
    assert set(flat) == {"map50", "map50_95"} | per_class


def test_gate_metrics_keys() -> None:
    assert set(gate_metrics(report())) == {
        "map50",
        "fire_recall",
        "fire_precision",
        "smoke_recall",
        "smoke_precision",
    }


def test_metrics_at_operating_threshold() -> None:
    px = np.linspace(0, 1, 1000)
    box = SimpleNamespace(
        px=px,
        ap_class_index=np.array([0, 1]),
        p_curve=np.vstack([px, px]),  # precision == confidence
        r_curve=np.vstack([1 - px, 1 - px]),  # recall falls as confidence rises
        ap50=np.array([0.6, 0.8]),
        ap=np.array([0.3, 0.5]),
        map50=0.7,
        map=0.4,
    )
    result = metrics_at_threshold(box, {0: "smoke", 1: "fire"}, threshold=0.25)
    assert result["classes"]["fire"]["recall"] == pytest.approx(0.75, abs=1e-3)
    assert result["classes"]["fire"]["precision"] == pytest.approx(0.25, abs=1e-3)
    assert result["classes"]["smoke"]["ap50"] == 0.6


class FakeTensor:
    def __init__(self, values):
        self.values = np.asarray(values, dtype=float)

    def cpu(self):
        return self.values


class FakeBoxes:
    def __init__(self, xyxy, conf, cls):
        self.xyxy, self.conf, self.cls = FakeTensor(xyxy), FakeTensor(conf), FakeTensor(cls)

    def __len__(self):
        return len(self.conf.values)


def fake_result(xyxy, conf, cls, shape=(100, 200)):
    return SimpleNamespace(boxes=FakeBoxes(xyxy, conf, cls), orig_shape=shape)


CONTRACT = {"class_names": {0: "smoke", 1: "fire"}, "output": {"box_tolerance_px": 1.0}}


def test_contract_accepts_valid_output() -> None:
    result = fake_result([[10, 10, 50, 50]], [0.9], [1])
    assert check_detections(result, width=200, height=100, contract=CONTRACT) == []


@pytest.mark.parametrize(
    ("result", "problem"),
    [
        (fake_result([[10, 10, 50, 50]], [1.5], [1]), "confidence"),
        (fake_result([[10, 10, 50, 50]], [0.9], [5]), "unknown class"),
        (fake_result([[10, 10, 500, 50]], [0.9], [0]), "outside the image"),
        (fake_result([[10, 10, 50, 50]], [0.9], [0], shape=(640, 640)), "orig_shape"),
    ],
)
def test_contract_rejects_invalid_output(result, problem: str) -> None:
    problems = check_detections(result, width=200, height=100, contract=CONTRACT)
    assert any(problem in p for p in problems)
