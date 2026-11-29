"""Quality gate: decide whether the candidate model may be registered.

Checks, all of which must pass:
  1. accuracy    recall/precision per class at the operating threshold, mAP50
  2. regression  no metric drops more than `max_regression` vs the champion
  3. latency     CPU p95 under `max_latency_p95_ms`
  4. checksum    weights on disk match the sha256 recorded at training time
  5. contract    task, class names and I/O match contracts/model_contract.yaml

The gate fails closed: if the champion cannot be looked up the gate fails,
unless FIREGUARD_SKIP_CHAMPION_CHECK=1 is set (recorded in the report).
"""

import os
from pathlib import Path
from typing import Any

from .evaluate import flatten_eval
from .paths import CANDIDATE_DIR, EVAL_REPORT, GATE_REPORT, LATENCY_REPORT
from .utils import int_keys, load_card, read_json, sha256_file, write_json

SKIP_CHAMPION_ENV = "FIREGUARD_SKIP_CHAMPION_CHECK"
CONTRACT_SAMPLES = 3  # real labelled test images run through the contract check


def _check(name: str, passed: bool, value: Any, threshold: Any, detail: str = "") -> dict:
    return {
        "name": name,
        "passed": bool(passed),
        "value": value,
        "threshold": threshold,
        "detail": detail,
    }


def gate_metrics(report: dict) -> dict[str, float]:
    """The eval metrics the gate compares against the champion."""
    return {
        key: value
        for key, value in flatten_eval(report).items()
        if key == "map50" or key.endswith(("_recall", "_precision"))
    }


def evaluate_gates(
    gates: dict[str, Any],
    eval_report: dict[str, Any],
    latency: dict[str, Any],
    champion: dict[str, float] | None,
) -> list[dict]:
    """Pure decision logic for accuracy, regression and latency checks."""
    checks = []
    classes = eval_report["classes"]
    for name, minimum in gates["min_recall"].items():
        value = classes.get(name, {}).get("recall", 0.0)
        checks.append(_check(f"recall.{name}", value >= minimum, round(value, 4), minimum))
    for name, minimum in gates.get("min_precision", {}).items():
        value = classes.get(name, {}).get("precision", 0.0)
        checks.append(_check(f"precision.{name}", value >= minimum, round(value, 4), minimum))
    checks.append(
        _check(
            "map50",
            eval_report["map50"] >= gates["min_map50"],
            round(eval_report["map50"], 4),
            gates["min_map50"],
        )
    )

    if champion:
        current = gate_metrics(eval_report)
        for metric, previous in sorted(champion.items()):
            if metric not in current:
                continue
            floor = previous - gates["max_regression"]
            checks.append(
                _check(
                    f"regression.{metric}",
                    current[metric] >= floor,
                    round(current[metric], 4),
                    round(floor, 4),
                    f"champion {previous:.4f}",
                )
            )

    p95 = latency["p95_ms"]
    checks.append(
        _check(
            "latency.p95_ms",
            p95 <= gates["max_latency_p95_ms"],
            round(p95, 1),
            gates["max_latency_p95_ms"],
            latency["device"],
        )
    )
    return checks


def champion_metrics(config: dict[str, Any], skip: bool) -> tuple[dict[str, float] | None, str]:
    """Gate metrics of the model behind the champion alias, if there is one."""
    if skip:
        return None, f"skipped ({SKIP_CHAMPION_ENV}=1)"
    from mlflow.exceptions import MlflowException

    from .tracking import registry_client

    client = registry_client(config)
    settings = config["mlflow"]
    try:
        version = client.get_model_version_by_alias(
            settings["registered_model"], settings["champion_alias"]
        )
    except MlflowException:
        return None, "no champion registered yet"
    metrics = {
        key.removeprefix("gate."): float(value)
        for key, value in version.tags.items()
        if key.startswith("gate.")
    }
    return metrics or None, f"champion v{version.version}"


def run_gate(
    config: dict[str, Any],
    report_path: str | Path = GATE_REPORT,
    eval_report: str | Path = EVAL_REPORT,
    latency_report: str | Path = LATENCY_REPORT,
) -> dict[str, Any]:
    from ultralytics import YOLO

    from .contract import check_model_contract, load_contract
    from .data_checks import labelled_images

    skip = os.environ.get(SKIP_CHAMPION_ENV) == "1"
    card, weights = load_card(CANDIDATE_DIR)
    evaluation = read_json(eval_report)
    latency = read_json(latency_report)

    champion, champion_source = champion_metrics(config, skip)
    checks = evaluate_gates(config["gates"], evaluation, latency, champion)

    actual = sha256_file(weights)
    checks.append(
        _check("checksum.weights", actual == card["sha256"], actual[:12], card["sha256"][:12])
    )

    # Real frames of the primary safety class (first key of gates.min_recall, i.e. fire),
    # so the contract check exercises the detection output path.
    names = int_keys(config["data"]["class_names"])
    primary = next(iter(config["gates"]["min_recall"]))
    primary_id = next(class_id for class_id, name in names.items() if name == primary)
    samples = labelled_images(
        config["data"]["dir"], config["evaluation"]["split"], CONTRACT_SAMPLES, primary_id
    )
    compat = check_model_contract(YOLO(str(weights)), load_contract(), samples)
    checks.append(
        _check(
            "contract.io",
            compat["passed"],
            compat["inputs_checked"],
            "all",
            "; ".join(compat["problems"][:5]),
        )
    )

    passed = all(check["passed"] for check in checks)
    report = {
        "passed": passed,
        "sha256": card["sha256"],
        "mlflow_run_id": card["mlflow_run_id"],
        "champion": champion_source,
        "metrics": gate_metrics(evaluation),
        "checks": checks,
    }
    write_json(report_path, report)
    _log(config, card["mlflow_run_id"], report, skip)

    for check in checks:
        status = "PASS" if check["passed"] else "FAIL"
        print(
            f"[{status}] {check['name']}: {check['value']} (threshold {check['threshold']}) "
            f"{check['detail']}"
        )
    if not passed:
        failed = [check["name"] for check in checks if not check["passed"]]
        raise SystemExit(f"Quality gate FAILED: {', '.join(failed)}. Model rejected.")
    print("Quality gate PASSED.")
    return report


def _log(config: dict[str, Any], run_id: str, report: dict, skip: bool) -> None:
    """Tag the training run with the verdict. Tolerates a missing MLflow only when skipping."""
    import mlflow

    from .tracking import resume_run

    try:
        with resume_run(config, run_id):
            mlflow.set_tag("gate", "passed" if report["passed"] else "failed")
            mlflow.log_dict(report, "gate/gate.json")
    except Exception as error:
        if not skip:
            raise
        print(f"Warning: gate result not logged to MLflow ({error})")
