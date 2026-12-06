"""Prometheus metrics and the per-prediction JSON log of the API (fake detector, no torch)."""

import json
import logging
import socket
import urllib.request
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from serving.metrics import OTHER_METHOD, PREDICTION_LOGGER, UNMATCHED_ROUTE
from serving.model import LoadedModel
from serving.settings import Settings
from src.features import feature_columns
from tests.test_serving import API_KEY, METADATA, FakeDetector, client_for, image_bytes, post_image

KEY_HEADERS = {"X-API-Key": API_KEY}


def sample(client: TestClient, name: str, **labels: str) -> float | None:
    return cast(FastAPI, client.app).state.metrics.registry.get_sample_value(name, labels)


@pytest.fixture
def auth_client():
    with client_for(LoadedModel(FakeDetector(0.9), METADATA), api_key=API_KEY) as test_client:
        yield test_client


@pytest.fixture
def prediction_lines():
    """Messages of the fireguard.predictions logger (it does not propagate to the root)."""
    lines: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler = Collect()
    logger = logging.getLogger(PREDICTION_LOGGER)
    logger.addHandler(handler)
    yield lines
    logger.removeHandler(handler)


def test_metrics_need_no_key_even_when_auth_is_on(auth_client: TestClient) -> None:
    response = auth_client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "fireguard_model_ready 1.0" in response.text
    assert API_KEY not in response.text
    assert auth_client.get("/metadata").status_code == 401  # the rest stays protected


def test_metrics_are_not_in_the_openapi_schema(auth_client: TestClient) -> None:
    assert "/metrics" not in auth_client.get("/openapi.json").json()["paths"]


def test_predict_updates_the_counters(auth_client: TestClient) -> None:
    for _ in range(2):
        assert post_image(auth_client, image_bytes(), headers=KEY_HEADERS).status_code == 200

    assert sample(auth_client, "fireguard_predictions_total") == 2
    assert sample(auth_client, "fireguard_alerts_total") == 2
    assert sample(auth_client, "fireguard_detections_total", **{"class": "fire"}) == 2
    assert sample(auth_client, "fireguard_detections_total", **{"class": "smoke"}) == 0
    assert sample(auth_client, "fireguard_inference_duration_seconds_count") == 2
    assert sample(auth_client, "fireguard_boxes_per_image_sum") == 2
    assert sample(auth_client, "fireguard_image_width_pixels_sum") == 2 * 32
    labels = {"route": "/predict", "method": "POST", "status": "200"}
    assert sample(auth_client, "fireguard_http_requests_total", **labels) == 2
    assert sample(auth_client, "fireguard_http_request_duration_seconds_count", route="/predict")


def test_rejections_are_counted_by_status(auth_client: TestClient) -> None:
    post_image(auth_client, image_bytes())  # no key
    post_image(auth_client, b"not an image", headers=KEY_HEADERS)
    for status in ("401", "415"):
        labels = {"route": "/predict", "method": "POST", "status": status}
        assert sample(auth_client, "fireguard_http_requests_total", **labels) == 1
    assert sample(auth_client, "fireguard_predictions_total") == 0


def test_labels_are_route_templates_not_raw_paths(auth_client: TestClient) -> None:
    auth_client.get("/no/such/path/12345")
    auth_client.get("/static/dashboard.js")
    text = auth_client.get("/metrics").text
    assert "12345" not in text and "dashboard.js" not in text
    unmatched = {"route": UNMATCHED_ROUTE, "method": "GET", "status": "404"}
    assert sample(auth_client, "fireguard_http_requests_total", **unmatched) == 1
    static = {"route": "/static", "method": "GET", "status": "200"}
    assert sample(auth_client, "fireguard_http_requests_total", **static) == 1


def test_unknown_methods_share_one_label(auth_client: TestClient) -> None:
    # Any token is a valid HTTP method; each one must not become a new time series.
    for method in ("FOOBAR", "X-SCAN-1", "PROPFIND"):
        auth_client.request(method, "/health")
    other = {"route": "/health", "method": OTHER_METHOD, "status": "405"}
    assert sample(auth_client, "fireguard_http_requests_total", **other) == 3
    assert (
        sample(
            auth_client,
            "fireguard_http_requests_total",
            route="/health",
            method="FOOBAR",
            status="405",
        )
        is None
    )


def test_model_info_and_readiness(auth_client: TestClient) -> None:
    info = {"version": "7", "sha256": METADATA.sha256[:12], "threshold": "0.25"}
    assert sample(auth_client, "fireguard_model_info", **info) == 1
    with client_for(LoadedModel(None, None, ["broken"])) as broken:
        assert sample(broken, "fireguard_model_ready") == 0
        assert broken.get("/metrics").status_code == 200


def test_prediction_log_line(auth_client: TestClient, prediction_lines: list[str]) -> None:
    files = {"file": ("secret-name.png", image_bytes(), "image/png")}
    assert auth_client.post("/predict", files=files, headers=KEY_HEADERS).status_code == 200

    assert len(prediction_lines) == 1
    record = json.loads(prediction_lines[0])
    columns = feature_columns(METADATA.class_names.values())
    expected = {"ts", "logger", "model_version", "alert", "inference_ms", *columns}
    assert set(record) == expected
    assert record["logger"] == PREDICTION_LOGGER and record["model_version"] == "7"
    assert (record["width"], record["height"], record["n_boxes"]) == (32, 24, 1)
    assert record["count_fire"] == 1 and record["max_conf_fire"] == 0.9
    assert record["count_smoke"] == 0 and record["max_conf_smoke"] == 0.0
    assert record["alert"] is True
    for forbidden in (API_KEY, "secret-name", "testclient", "127.0.0.1"):
        assert forbidden not in prediction_lines[0]


def test_no_log_line_without_a_prediction(
    auth_client: TestClient, prediction_lines: list[str]
) -> None:
    post_image(auth_client, b"not an image", headers=KEY_HEADERS)
    assert prediction_lines == []


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_metrics_port_moves_metrics_off_the_api_port() -> None:
    port = free_port()
    model = LoadedModel(FakeDetector(0.9), METADATA)
    with client_for(model, metrics_port=port) as test_client:
        assert test_client.get("/metrics").status_code == 404
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as response:
            assert b"fireguard_model_ready 1.0" in response.read()


def test_settings_read_the_metrics_port(monkeypatch) -> None:
    monkeypatch.setenv("FIREGUARD_METRICS_PORT", "9090")
    assert Settings.from_env().metrics_port == 9090
    monkeypatch.delenv("FIREGUARD_METRICS_PORT")
    assert Settings(model_dir=Path("unused")).metrics_port is None
