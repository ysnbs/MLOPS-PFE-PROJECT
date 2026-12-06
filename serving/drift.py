"""Drift job: production prediction features (from Loki) vs the model's val-split reference.

Run as a Kubernetes CronJob (chart value drift.enabled) from the `drift` image, which holds
release.json and drift_reference.csv of exactly the deployed model version:

    python -m serving.drift

1. Reads /opt/model/release.json and drift_reference.csv (sha256 checked against release.json).
2. Queries Loki for the `fireguard.predictions` log lines of the last window, keeping only
   those of this model version (one JSON line per /predict, written by serving/metrics.py with
   the features of src/features.py, the same code that built the reference).
3. Fewer rows than min_rows: "insufficient data" (no drift verdict), still pushed.
4. Otherwise Evidently's DataDriftPreset per feature; writes the HTML report (keeps the last
   N) and pushes fireguard_drift_* metrics to the Pushgateway (scraped by Prometheus).
Exit 0 when the job ran (drift or not); non-zero when Loki, the Pushgateway or the reference
is unusable, so the Job fails and Kubernetes/alerting sees it.

Settings: FIREGUARD_DRIFT_* environment variables (see DriftSettings.from_env).
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.paths import DRIFT_REFERENCE, RELEASE
from src.utils import read_json, sha256_file

JOB = "fireguard-drift"
PREDICTION_LOGGER = "fireguard.predictions"  # serving/metrics.py (not imported: no FastAPI here)
LOKI_PAGE = 5000  # Loki's default max_entries_limit_per_query
NANOSECONDS = 1_000_000_000

HttpGet = Callable[[str], dict[str, Any]]


@dataclass(frozen=True)
class DriftSettings:
    loki_url: str = "http://loki.monitoring.svc:3100"
    pushgateway_url: str = "http://pushgateway.monitoring.svc:9091"
    # Stream selector of the API pods' logs (labels set by the Alloy log shipper).
    selector: str = '{namespace="prod", container="api"}'
    namespace: str = "prod"  # Pushgateway grouping key: one drift result per environment
    window_hours: float = 24.0
    min_rows: int = 200
    drift_share: float = 0.5  # dataset drift when at least this share of features drifted
    columns: tuple[str, ...] = ()  # features compared; empty = every reference column
    model_dir: Path = Path("/opt/model")
    report_dir: Path = Path("/reports")
    keep_reports: int = 14
    timeout_seconds: float = 30.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "DriftSettings":
        env = dict(os.environ if env is None else env)
        default = cls()

        def get(name: str, value: Any) -> str:
            return env.get(f"FIREGUARD_DRIFT_{name}", str(value))

        columns = get("COLUMNS", "")
        return cls(
            loki_url=get("LOKI_URL", default.loki_url).rstrip("/"),
            pushgateway_url=get("PUSHGATEWAY_URL", default.pushgateway_url).rstrip("/"),
            selector=get("SELECTOR", default.selector),
            namespace=get("NAMESPACE", default.namespace),
            window_hours=float(get("WINDOW_HOURS", default.window_hours)),
            min_rows=int(get("MIN_ROWS", default.min_rows)),
            drift_share=float(get("SHARE", default.drift_share)),
            columns=tuple(c.strip() for c in columns.split(",") if c.strip()),
            model_dir=Path(get("MODEL_DIR", default.model_dir)),
            report_dir=Path(get("REPORT_DIR", default.report_dir)),
            keep_reports=int(get("KEEP_REPORTS", default.keep_reports)),
            timeout_seconds=float(get("TIMEOUT_SECONDS", default.timeout_seconds)),
        )


def load_reference(model_dir: Path) -> tuple[dict[str, Any], Any]:
    """release.json and the reference DataFrame; raises ValueError if they do not match."""
    import pandas as pd

    release = read_json(model_dir / RELEASE)
    reference = model_dir / DRIFT_REFERENCE
    expected = release.get("drift_reference_sha256")
    if not expected or not reference.exists():
        raise ValueError(f"{model_dir} has no drift reference for model v{release['version']}")
    if sha256_file(reference) != expected:
        raise ValueError(f"{reference} does not match drift_reference_sha256 in {RELEASE}")
    return release, pd.read_csv(reference)


def logql(selector: str) -> str:
    """Prediction lines only; the JSON is parsed here, not in Loki."""
    return f'{selector} |= "{PREDICTION_LOGGER}"'


def parse_streams(
    payload: dict[str, Any], model_version: str, columns: list[str]
) -> tuple[list[dict[str, float]], int, int]:
    """Rows of `columns` from a Loki query_range answer, the entry count and the last timestamp.

    Skips lines that are not prediction records of `model_version` or lack a column, so a
    rollout (two versions logging at once) never mixes models in one comparison.
    """
    if payload.get("status") != "success":
        raise ValueError(f"Loki answered status {payload.get('status')!r}")
    rows, entries, last = [], 0, 0
    for stream in payload["data"]["result"]:
        for timestamp, line in stream["values"]:
            entries += 1
            last = max(last, int(timestamp))
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if record.get("logger") != PREDICTION_LOGGER:
                continue
            if str(record.get("model_version")) != model_version:
                continue
            if all(isinstance(record.get(c), int | float) for c in columns):
                rows.append({c: float(record[c]) for c in columns})
    return rows, entries, last


def http_get_json(url: str, timeout: float) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.load(response)


def fetch_rows(
    settings: DriftSettings,
    model_version: str,
    columns: list[str],
    end_ns: int,
    http_get: HttpGet,
) -> list[dict[str, float]]:
    """Every prediction row of the window, paging forward through Loki's entry limit."""
    start = end_ns - int(settings.window_hours * 3600 * NANOSECONDS)
    rows: list[dict[str, float]] = []
    while True:
        query = urllib.parse.urlencode(
            {
                "query": logql(settings.selector),
                "start": start,
                "end": end_ns,
                "limit": LOKI_PAGE,
                "direction": "forward",
            }
        )
        page, entries, last = parse_streams(
            http_get(f"{settings.loki_url}/loki/api/v1/query_range?{query}"),
            model_version,
            columns,
        )
        rows += page
        if entries < LOKI_PAGE:
            return rows
        start = last + 1  # the page was full: continue after its newest entry


def drift_summary(reference: Any, current: Any, drift_share: float) -> tuple[dict[str, Any], Any]:
    """Evidently DataDriftPreset over the shared columns: summary dict and the snapshot."""
    from evidently import Report
    from evidently.presets import DataDriftPreset

    snapshot = Report([DataDriftPreset(drift_share=drift_share)]).run(
        current_data=current, reference_data=reference
    )
    features, share = {}, None
    for metric in snapshot.dict()["metrics"]:
        config, value = metric["config"], metric["value"]
        if config["type"].endswith(":DriftedColumnsCount"):
            share = float(value["share"])
        elif config["type"].endswith(":ValueDrift"):
            # Statistical tests drift below their p-value threshold, distances at or above it.
            score, threshold = float(value), float(config["threshold"])
            p_value = "p_value" in config["method"]
            drifted = score < threshold if p_value else score >= threshold
            features[config["column"]] = {
                "score": score,
                "method": config["method"],
                "threshold": threshold,
                "drifted": drifted,
            }
    if share is None:
        raise ValueError("Evidently returned no DriftedColumnsCount metric")
    return {"share": share, "detected": share >= drift_share, "features": features}, snapshot


def save_report(snapshot: Any, settings: DriftSettings, model_version: str, now: datetime) -> Path:
    """HTML report in report_dir; only the newest keep_reports are kept."""
    settings.report_dir.mkdir(parents=True, exist_ok=True)
    path = settings.report_dir / f"drift-{now:%Y%m%dT%H%M%SZ}-v{model_version}.html"
    snapshot.save_html(str(path))
    reports = sorted(settings.report_dir.glob("drift-*.html"))
    for old in reports[: max(0, len(reports) - settings.keep_reports)]:
        old.unlink()
    return path


def push_metrics(settings: DriftSettings, result: dict[str, Any], push: Callable) -> None:
    """Replace this environment's drift group on the Pushgateway with the latest result."""
    from prometheus_client import CollectorRegistry, Gauge

    registry = CollectorRegistry()

    def gauge(name: str, doc: str, labels: tuple[str, ...] = ()) -> Gauge:
        return Gauge(name, doc, labels, registry=registry)

    gauge("fireguard_drift_last_run_timestamp_seconds", "When the drift job last ran.").set(
        result["timestamp"]
    )
    gauge("fireguard_drift_rows", "Production rows compared with the reference.").set(
        result["rows"]
    )
    info = gauge("fireguard_drift_info", "Always 1; the model version compared.", ("version",))
    info.labels(result["model_version"]).set(1)
    insufficient = result["status"] == "insufficient_data"
    gauge("fireguard_drift_insufficient_data", "1 when there were fewer rows than min_rows.").set(
        int(insufficient)
    )
    if not insufficient:
        gauge("fireguard_drift_share", "Share of features that drifted.").set(result["share"])
        gauge("fireguard_drift_detected", "1 when the drifted share reached drift_share.").set(
            int(result["detected"])
        )
        scores = gauge("fireguard_drift_feature_score", "Drift score per feature.", ("feature",))
        flags = gauge("fireguard_drift_feature_detected", "1 when a feature drifted.", ("feature",))
        for feature, values in result["features"].items():
            scores.labels(feature).set(values["score"])
            flags.labels(feature).set(int(values["drifted"]))
    push(
        settings.pushgateway_url,
        job=JOB,
        grouping_key={"namespace": settings.namespace},
        registry=registry,
        timeout=settings.timeout_seconds,
    )


def run(
    settings: DriftSettings,
    http_get: HttpGet | None = None,
    push: Callable | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One drift check; returns the summary that is also printed as one JSON line."""
    import pandas as pd
    from prometheus_client import push_to_gateway

    now = now or datetime.now(UTC)
    http_get = http_get or (lambda url: http_get_json(url, settings.timeout_seconds))
    release, reference = load_reference(settings.model_dir)
    columns = list(settings.columns or reference.columns)
    missing = sorted(set(columns) - set(reference.columns))
    if missing:
        raise ValueError(f"columns {missing} are not in the drift reference")
    version = str(release["version"])

    rows = fetch_rows(settings, version, columns, int(now.timestamp() * NANOSECONDS), http_get)
    result: dict[str, Any] = {
        "job": JOB,
        "namespace": settings.namespace,
        "model_version": version,
        "timestamp": now.timestamp(),
        "window_hours": settings.window_hours,
        "rows": len(rows),
        "min_rows": settings.min_rows,
    }
    if len(rows) < settings.min_rows:
        result["status"] = "insufficient_data"
    else:
        summary, snapshot = drift_summary(
            reference[columns], pd.DataFrame(rows), settings.drift_share
        )
        report = save_report(snapshot, settings, version, now)
        result |= {"status": "ok", **summary, "report": str(report)}
    push_metrics(settings, result, push or push_to_gateway)
    return result


def main() -> None:
    started = time.perf_counter()
    try:
        result = run(DriftSettings.from_env())
    except Exception as error:  # one clear line in the job log (Loki), then a failed Job
        print(
            json.dumps({"job": JOB, "status": "error", "error": f"{type(error).__name__}: {error}"})
        )
        sys.exit(1)
    result["seconds"] = round(time.perf_counter() - started, 2)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
