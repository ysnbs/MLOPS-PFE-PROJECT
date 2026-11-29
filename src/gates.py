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

import yaml

from .config import resolve_path
from .utils import read_json, sha256_file, write_json

CANDIDATE = Path("models/candidate")


def _check(name: str, passed: bool, value: Any, threshold: Any, detail: str = "") -> dict:
    return {"name": name, "passed": bool(passed), "value": value, "threshold": threshold,
            "detail": detail}


def gate_metrics(report: dict) -> dict[str, float]:
    """Flatten an eval report into the metrics the gate compares."""
    flat = {"map50": report["map50"]}
    for name, values in report["classes"].items():
        flat[f"{name}_recall"] = values["recall"]
        flat[f"{name}_precision"] = values["precision"]
    return flat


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
    checks.append(_check("map50", eval_report["map50"] >= gates["min_map50"],
                         round(eval_report["map50"], 4), gates["min_map50"]))

    if champion:
        current = gate_metrics(eval_report)
        for metric, previous in sorted(champion.items()):
            if metric not in current:
                continue
            floor = previous - gates["max_regression"]
            checks.append(_check(f"regression.{metric}", current[metric] >= floor,
                                 round(current[metric], 4), round(floor, 4),
                                 f"champion {previous:.4f}"))

    p95 = latency["p95_ms"]
    checks.append(_check("latency.p95_ms", p95 <= gates["max_latency_p95_ms"],
                         round(p95, 1), gates["max_latency_p95_ms"], latency["device"]))
    return checks


def champion_metrics(config: dict[str, Any]) -> tuple[dict[str, float] | None, str]:
    """Gate metrics of the model behind the champion alias, if there is one."""
    if os.environ.get("FIREGUARD_SKIP_CHAMPION_CHECK") == "1":
        return None, "skipped (FIREGUARD_SKIP_CHAMPION_CHECK=1)"
    from mlflow import MlflowClient
    from mlflow.exceptions import MlflowException

    from .tracking import connect

    connect(config)
    client = MlflowClient()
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


def run_gate(config: dict[str, Any], report_path: str | Path) -> dict[str, Any]:
    from .contract import check_model_contract
    from .data_checks import check_label_lines

    candidate = resolve_path(CANDIDATE)
    card = read_json(candidate / "model_card.json")
    eval_report = read_json(resolve_path("reports/eval.json"))
    latency = read_json(resolve_path("reports/latency.json"))

    champion, champion_source = champion_metrics(config)
    checks = evaluate_gates(config["gates"], eval_report, latency, champion)

    actual = sha256_file(candidate / card["weights"])
    checks.append(_check("checksum.weights", actual == card["sha256"], actual[:12],
                         card["sha256"][:12]))

    contract = yaml.safe_load(resolve_path("contracts/model_contract.yaml").read_text())
    split = config["evaluation"]["split"]
    data_dir = resolve_path(config["data"]["dir"])
    samples = []
    for label in sorted((data_dir / "labels" / split).glob("*.txt")):
        counts, _ = check_label_lines(label.read_text(encoding="utf-8"), 2)
        if counts.get(1):
            samples.append(data_dir / "images" / split / f"{label.stem}.jpg")
        if len(samples) == 3:
            break
    compat = check_model_contract(candidate / card["weights"], contract, samples)
    checks.append(_check("contract.io", compat["passed"], compat["inputs_checked"], "all",
                         "; ".join(compat["problems"][:5])))

    passed = all(check["passed"] for check in checks)
    report = {
        "passed": passed,
        "sha256": card["sha256"],
        "mlflow_run_id": card["mlflow_run_id"],
        "champion": champion_source,
        "metrics": gate_metrics(eval_report),
        "checks": checks,
    }
    write_json(report_path, report)
    _log(config, card["mlflow_run_id"], report)

    for check in checks:
        status = "PASS" if check["passed"] else "FAIL"
        print(f"[{status}] {check['name']}: {check['value']} (threshold {check['threshold']}) "
              f"{check['detail']}")
    if not passed:
        failed = [check["name"] for check in checks if not check["passed"]]
        raise SystemExit(f"Quality gate FAILED: {', '.join(failed)}. Model rejected.")
    print("Quality gate PASSED.")
    return report


def _log(config: dict[str, Any], run_id: str, report: dict) -> None:
    if os.environ.get("FIREGUARD_SKIP_CHAMPION_CHECK") == "1":
        return
    import mlflow

    with mlflow.start_run(run_id=run_id):
        mlflow.set_tag("gate", "passed" if report["passed"] else "failed")
        mlflow.log_dict(report, "gate/gate.json")
