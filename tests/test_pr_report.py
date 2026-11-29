from src.pr_report import MARKER, render

GATE = {
    "passed": True,
    "champion": "champion v2",
    "checks": [
        {"name": "recall.fire", "passed": True, "value": 0.85, "threshold": 0.8, "detail": ""},
        {
            "name": "latency.p95_ms",
            "passed": True,
            "value": 120.0,
            "threshold": 250,
            "detail": "cpu",
        },
    ],
}
LATENCY = {"device": "cpu", "imgsz": 640, "p50_ms": 80.0, "p95_ms": 120.0, "throughput_fps": 12.0}
DATA = {"passed": True, "test_set_sha256": "a62253b18548955c"}


def test_passing_report_lists_checks_and_plots() -> None:
    body = render(
        GATE,
        LATENCY,
        DATA,
        "success",
        "| metric | main | yassine |",
        {"eval: BoxPR_curve": "https://x/p.png"},
        "abcdef123",
        "https://run",
    )
    assert body.startswith(MARKER)
    assert "PASSED" in body and "FAILED" not in body
    assert "| `recall.fire` | 0.85 | 0.8 | ✅ |" in body
    assert "(cpu)" in body and "champion v2" in body
    assert "![eval: BoxPR_curve](https://x/p.png)" in body
    assert "vs <code>main</code>" in body and "`abcdef1`" in body


def test_failed_check_or_failed_run_reports_failure() -> None:
    failing = {**GATE, "passed": False, "checks": [{**GATE["checks"][0], "passed": False}]}
    assert "FAILED" in render(failing, LATENCY, DATA, "failure", "", {}, "abc", "u")
    # A passing gate.json from an earlier run does not count if this run failed.
    assert "FAILED" in render(GATE, LATENCY, DATA, "failure", "", {}, "abc", "u")


def test_pipeline_stopped_before_gate() -> None:
    body = render(None, None, None, "failure", "", {}, "abc", "u")
    assert "stopped before the gate" in body and "Plots" not in body
