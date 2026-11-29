"""API behaviour with a fake detector: no torch or ultralytics needed."""

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import serving.model
from serving.app import create_app
from serving.model import LoadedModel, load_model
from serving.schemas import Detection, Metadata
from serving.settings import Settings
from src.release import RELEASE
from src.utils import sha256_file, write_json

THRESHOLD = 0.25
METADATA = Metadata(
    registered_model="fireguard-detector",
    model_version="7",
    sha256="0" * 64,
    mlflow_run_id="run",
    git_commit="abc",
    class_names={0: "smoke", 1: "fire"},
    imgsz=640,
    confidence_threshold=THRESHOLD,
    versions={"ultralytics": "8.4.171"},
)


class FakeDetector:
    names = {0: "smoke", 1: "fire"}

    def __init__(self, confidence: float) -> None:
        self.confidence = confidence

    def predict(self, image: Image.Image) -> list[Detection]:
        assert image.mode == "RGB"
        return [
            Detection(xyxy=(1, 2, 3, 4), confidence=self.confidence, class_id=1, class_name="fire")
        ]


def client_for(model: LoadedModel, **settings) -> TestClient:
    app = create_app(Settings(model_dir=Path("unused"), **settings), loader=lambda _: model)
    return TestClient(app)


@pytest.fixture
def client():
    with client_for(LoadedModel(FakeDetector(0.9), METADATA)) as test_client:
        yield test_client


def image_bytes(mode: str = "RGB", fmt: str = "PNG", size=(32, 24)) -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, size).save(buffer, format=fmt)
    return buffer.getvalue()


def post_image(client: TestClient, data: bytes, name: str = "frame.png"):
    return client.post("/predict", files={"file": (name, data, "application/octet-stream")})


def test_health_is_always_ok() -> None:
    with client_for(LoadedModel(None, None, ["broken"])) as test_client:
        assert test_client.get("/health").json() == {"status": "ok"}


def test_ready(client: TestClient) -> None:
    assert client.get("/ready").json() == {"ready": True, "problems": []}


def test_not_ready_reports_problems() -> None:
    with client_for(LoadedModel(None, None, ["sha256 mismatch"])) as test_client:
        response = test_client.get("/ready")
        assert response.status_code == 503
        assert response.json() == {"ready": False, "problems": ["sha256 mismatch"]}
        assert test_client.get("/metadata").status_code == 503
        assert post_image(test_client, image_bytes()).status_code == 503


def test_contract_problems_mean_not_ready() -> None:
    model = LoadedModel(FakeDetector(0.9), METADATA, ["contract: task 'segment' != 'detect'"])
    with client_for(model) as test_client:
        assert test_client.get("/ready").status_code == 503


def test_metadata(client: TestClient) -> None:
    body = client.get("/metadata").json()
    assert body["model_version"] == "7"
    assert body["class_names"] == {"0": "smoke", "1": "fire"}
    assert body["confidence_threshold"] == THRESHOLD
    assert set(body) == set(Metadata.model_fields)


def test_predict_raises_alert(client: TestClient) -> None:
    response = post_image(client, image_bytes())
    assert response.status_code == 200
    body = response.json()
    assert body["alert"] is True and body["threshold"] == THRESHOLD
    assert (body["image_width"], body["image_height"]) == (32, 24)
    assert body["model_version"] == "7" and body["inference_ms"] >= 0
    assert body["detections"] == [
        {"xyxy": [1, 2, 3, 4], "confidence": 0.9, "class_id": 1, "class_name": "fire"}
    ]


def test_low_confidence_detection_is_no_alert() -> None:
    with client_for(LoadedModel(FakeDetector(0.1), METADATA)) as test_client:
        body = post_image(test_client, image_bytes()).json()
    assert body["alert"] is False and len(body["detections"]) == 1


@pytest.mark.parametrize(("mode", "fmt"), [("L", "PNG"), ("RGBA", "PNG"), ("RGB", "JPEG")])
def test_predict_accepts_modes_and_formats(client: TestClient, mode: str, fmt: str) -> None:
    assert post_image(client, image_bytes(mode, fmt)).status_code == 200


def test_non_image_is_unsupported(client: TestClient) -> None:
    assert post_image(client, b"not an image", "notes.txt").status_code == 415


def test_disallowed_format_is_unsupported(client: TestClient) -> None:
    assert post_image(client, image_bytes(fmt="GIF"), "a.gif").status_code == 415


def test_file_over_limit_is_rejected() -> None:
    with client_for(LoadedModel(FakeDetector(0.9), METADATA), max_upload_bytes=1000) as test_client:
        assert post_image(test_client, b"x" * 1001).status_code == 413
        assert post_image(test_client, image_bytes()).status_code == 200


def test_body_over_limit_is_rejected_before_parsing(client: TestClient) -> None:
    assert post_image(client, b"x" * (12 << 20)).status_code == 413


def test_too_many_pixels_is_rejected() -> None:
    with client_for(LoadedModel(FakeDetector(0.9), METADATA), max_pixels=100) as test_client:
        assert post_image(test_client, image_bytes(size=(20, 20))).status_code == 413


def test_missing_file_is_validation_error(client: TestClient) -> None:
    assert client.post("/predict").status_code == 422


def test_load_model_refuses_mismatched_weights(tmp_path: Path, monkeypatch) -> None:
    def never(*args, **kwargs):
        raise AssertionError("weights must not be loaded")

    monkeypatch.setattr(serving.model, "YoloDetector", never)
    (tmp_path / "best.pt").write_bytes(b"tampered")
    write_json(tmp_path / "model_card.json", {"weights": "best.pt", "sha256": "1" * 64})
    write_json(tmp_path / RELEASE, {"sha256": "1" * 64})

    loaded = load_model(Settings(model_dir=tmp_path))
    assert not loaded.ready and loaded.detector is None
    assert "sha256 mismatch" in loaded.problems[0]
    assert sha256_file(tmp_path / "best.pt") in loaded.problems[0]


def test_load_model_reports_missing_files(tmp_path: Path) -> None:
    loaded = load_model(Settings(model_dir=tmp_path))
    assert not loaded.ready and loaded.problems


def test_uploads_bypass_patched_image_open(client: TestClient, monkeypatch) -> None:
    def patched(*args, **kwargs):  # what Ultralytics installs: may pip-install plugins
        raise AssertionError("patched PIL.Image.open must not decode uploads")

    monkeypatch.setattr(Image, "open", patched)
    assert post_image(client, image_bytes()).status_code == 200
    assert post_image(client, b"not an image", "notes.txt").status_code == 415
