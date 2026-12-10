"""Prometheus metrics of the API and the per-prediction JSON log line.

Each app gets its own CollectorRegistry (no global state between apps or tests). uvicorn runs
ONE worker per container (Dockerfile CMD; scale with more containers), so the plain in-process
registry is exact and prometheus_client's multiprocess mode (shared files under
PROMETHEUS_MULTIPROC_DIR) is not needed. Labels stay low-cardinality: route templates, method,
status and class names from the model; never image data, the API key or the client address.
"""

import json
import logging
import sys
from collections.abc import Iterable
from datetime import UTC, datetime

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    PlatformCollector,
    ProcessCollector,
)

from src.features import detection_features

from .schemas import Detection, Metadata

# Logger of the one-JSON-line-per-prediction stream (collected by a log store, read by
# serving.drift).
PREDICTION_LOGGER = "fireguard.predictions"
UNMATCHED_ROUTE = "unmatched"  # 404s: one label value, whatever the path was
# HTTP methods kept as label values; any other token (clients may send anything) is "other".
KNOWN_METHODS = frozenset({"GET", "POST", "HEAD", "OPTIONS"})
OTHER_METHOD = "other"

LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.15, 0.2, 0.25, 0.35, 0.5, 0.75, 1.0, 2.0, 5.0)
CONFIDENCE_BUCKETS = (0.1, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95)
BOX_BUCKETS = (0, 1, 2, 3, 5, 10, 20, 50)
SIDE_BUCKETS = (160, 320, 480, 640, 800, 1024, 1280, 1920, 2560, 4096)
GRAY_BUCKETS = (16, 32, 48, 64, 96, 128, 160, 192, 224, 255)


class Metrics:
    def __init__(self) -> None:
        self.registry = registry = CollectorRegistry()
        ProcessCollector(registry=registry)  # process_cpu_seconds_total, resident memory, fds
        PlatformCollector(registry=registry)

        self.requests = Counter(
            "fireguard_http_requests",
            "HTTP requests by route template, method and status code.",
            ["route", "method", "status"],
            registry=registry,
        )
        self.request_seconds = Histogram(
            "fireguard_http_request_duration_seconds",
            "Time to answer an HTTP request (whole request, incl. upload decoding).",
            ["route"],
            buckets=LATENCY_BUCKETS,
            registry=registry,
        )
        self.inference_seconds = Histogram(
            "fireguard_inference_duration_seconds",
            "Model forward pass only (one image).",
            buckets=LATENCY_BUCKETS,
            registry=registry,
        )
        self.predictions = Counter(
            "fireguard_predictions", "Images the model was run on.", registry=registry
        )
        self.alerts = Counter(
            "fireguard_alerts",
            "Predictions that raised an alert (a box at or above the operating threshold).",
            registry=registry,
        )
        self.detections = Counter(
            "fireguard_detections", "Detected boxes by class.", ["class"], registry=registry
        )
        self.confidence = Histogram(
            "fireguard_detection_confidence",
            "Confidence of the detected boxes by class.",
            ["class"],
            buckets=CONFIDENCE_BUCKETS,
            registry=registry,
        )
        self.boxes = Histogram(
            "fireguard_boxes_per_image",
            "Detected boxes per image.",
            buckets=BOX_BUCKETS,
            registry=registry,
        )
        self.image_width = Histogram(
            "fireguard_image_width_pixels",
            "Width of the decoded input images.",
            buckets=SIDE_BUCKETS,
            registry=registry,
        )
        self.image_height = Histogram(
            "fireguard_image_height_pixels",
            "Height of the decoded input images.",
            buckets=SIDE_BUCKETS,
            registry=registry,
        )
        self.brightness = Histogram(
            "fireguard_image_brightness",
            "Mean gray level (0-255) of the input images.",
            buckets=GRAY_BUCKETS,
            registry=registry,
        )
        self.contrast = Histogram(
            "fireguard_image_contrast",
            "Gray-level standard deviation of the input images.",
            buckets=GRAY_BUCKETS[:6],
            registry=registry,
        )
        self.model_info = Gauge(
            "fireguard_model_info",
            "Always 1; labels identify the served model.",
            ["version", "sha256", "threshold"],
            registry=registry,
        )
        self.model_ready = Gauge(
            "fireguard_model_ready",
            "1 when the model loaded and passed its contract self-test.",
            registry=registry,
        )

    def set_model(self, metadata: Metadata | None, ready: bool) -> None:
        """Model identity and readiness; pre-creates the per-class series at 0."""
        self.model_ready.set(int(ready))
        if metadata is None:
            return
        self.model_info.labels(
            version=metadata.model_version,
            sha256=metadata.sha256[:12],
            threshold=str(metadata.confidence_threshold),
        ).set(1)
        for name in metadata.class_names.values():
            self.detections.labels(name)
            self.confidence.labels(name)

    def observe_request(self, route: str, method: str, status: int, seconds: float) -> None:
        method = method if method in KNOWN_METHODS else OTHER_METHOD  # bounded cardinality
        self.requests.labels(route, method, str(status)).inc()
        self.request_seconds.labels(route).observe(seconds)

    def observe_prediction(
        self,
        image: dict[str, float],
        detections: Iterable[Detection],
        alert: bool,
        inference_seconds: float,
    ) -> None:
        self.inference_seconds.observe(inference_seconds)
        self.predictions.inc()
        if alert:
            self.alerts.inc()
        boxes = 0
        for detection in detections:
            boxes += 1
            self.detections.labels(detection.class_name).inc()
            self.confidence.labels(detection.class_name).observe(detection.confidence)
        self.boxes.observe(boxes)
        self.image_width.observe(image["width"])
        self.image_height.observe(image["height"])
        self.brightness.observe(image["brightness"])
        self.contrast.observe(image["contrast"])


def prediction_logger() -> logging.Logger:
    """The JSON-lines logger: bare messages on stdout, not repeated by the root handler."""
    logger = logging.getLogger(PREDICTION_LOGGER)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def prediction_record(
    metadata: Metadata,
    image: dict[str, float],
    detections: list[Detection],
    alert: bool,
    inference_ms: float,
) -> dict:
    """One log row: model version, the shared features (src.features), alert, latency.

    Only aggregates of the image and the detections: no pixels, file name, key or client IP.
    """
    pairs = ((d.class_name, d.confidence) for d in detections)
    return {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "logger": PREDICTION_LOGGER,
        "model_version": metadata.model_version,
        **image,
        **detection_features(pairs, metadata.class_names.values()),
        "alert": alert,
        "inference_ms": round(inference_ms, 2),
    }


def log_prediction(record: dict) -> None:
    prediction_logger().info(json.dumps(record, separators=(",", ":")))
