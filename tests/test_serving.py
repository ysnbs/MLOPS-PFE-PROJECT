"""API behaviour with a fake detector: no torch or ultralytics needed."""

import hmac
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import serving.app
import serving.model
from serving.app import create_app
from serving.model import LoadedModel, load_model
from serving.schemas import Detection, Metadata
from serving.settings import Settings, read_api_key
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


def post_image(client: TestClient, data: bytes, name: str = "frame.png", headers=None):
    files = {"file": (name, data, "application/octet-stream")}
    return client.post("/predict", files=files, headers=headers)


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


API_KEY = "s3cret-key"


@pytest.fixture
def auth_client():
    model = LoadedModel(FakeDetector(0.9), METADATA)
    with client_for(model, api_key=API_KEY) as test_client:
        yield test_client


@pytest.mark.parametrize("headers", [None, {"X-API-Key": "wrong"}, {"X-API-Key": ""}])
def test_protected_routes_reject_missing_or_wrong_key(auth_client: TestClient, headers) -> None:
    for response in (
        post_image(auth_client, image_bytes(), headers=headers),
        auth_client.get("/metadata", headers=headers),
    ):
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "APIKey"
        assert API_KEY not in response.text


def test_protected_routes_accept_right_key(auth_client: TestClient) -> None:
    headers = {"X-API-Key": API_KEY}
    assert post_image(auth_client, image_bytes(), headers=headers).status_code == 200
    response = auth_client.get("/metadata", headers=headers)
    assert response.status_code == 200 and response.json()["auth_required"] is True


def test_key_is_checked_before_the_body(auth_client: TestClient) -> None:
    assert auth_client.post("/predict").status_code == 401


def test_probes_need_no_key(auth_client: TestClient) -> None:
    assert auth_client.get("/health").status_code == 200
    assert auth_client.get("/ready").status_code == 200
    with client_for(LoadedModel(None, None, ["broken"]), api_key=API_KEY) as test_client:
        assert test_client.get("/health").status_code == 200
        assert test_client.get("/ready").status_code == 503


def test_auth_disabled_without_key(client: TestClient) -> None:
    assert client.get("/metadata").json()["auth_required"] is False
    assert post_image(client, image_bytes(), headers={"X-API-Key": "anything"}).status_code == 200


def test_key_compare_is_constant_time(auth_client: TestClient, monkeypatch) -> None:
    calls = []
    compare = hmac.compare_digest

    def spy(a, b):
        calls.append((type(a), type(b)))
        return compare(a, b)

    monkeypatch.setattr(serving.app.hmac, "compare_digest", spy)
    auth_client.get("/metadata", headers={"X-API-Key": "wrong"})
    assert calls == [(bytes, bytes)]


def test_openapi_declares_api_key_scheme(auth_client: TestClient) -> None:
    spec = auth_client.get("/openapi.json").json()
    assert spec["components"]["securitySchemes"]["APIKeyHeader"]["name"] == "X-API-Key"
    paths = spec["paths"]
    assert paths["/predict"]["post"]["security"] == [{"APIKeyHeader": []}]
    assert paths["/metadata"]["get"]["security"] == [{"APIKeyHeader": []}]
    assert "security" not in paths["/health"]["get"]
    assert "security" not in paths["/ready"]["get"]


def test_api_key_from_env() -> None:
    assert read_api_key({}) is None
    assert read_api_key({"FIREGUARD_API_KEY": ""}) is None
    assert read_api_key({"FIREGUARD_API_KEY": API_KEY}) == API_KEY


def test_api_key_file_wins_and_is_stripped(tmp_path: Path) -> None:
    key_file = tmp_path / "api-key"
    key_file.write_text(f"  {API_KEY}\n", encoding="utf-8")
    env = {"FIREGUARD_API_KEY_FILE": str(key_file), "FIREGUARD_API_KEY": "from-env"}
    assert read_api_key(env) == API_KEY


@pytest.mark.parametrize("content", [None, " \n"])
def test_broken_key_file_fails_closed(tmp_path: Path, content) -> None:
    key_file = tmp_path / "api-key"
    if content is not None:
        key_file.write_text(content, encoding="utf-8")
    with pytest.raises((OSError, ValueError)):
        read_api_key({"FIREGUARD_API_KEY_FILE": str(key_file)})


def test_settings_from_env_reads_key_file(tmp_path: Path, monkeypatch) -> None:
    key_file = tmp_path / "api-key"
    key_file.write_text(API_KEY, encoding="utf-8")
    monkeypatch.setenv("FIREGUARD_API_KEY_FILE", str(key_file))
    settings = Settings.from_env()
    assert settings.api_key == API_KEY and API_KEY not in repr(settings)


def test_dashboard_page_has_strict_csp(client: TestClient) -> None:
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    csp = response.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert 'src="/static/dashboard.js"' in response.text
    assert "<script>" not in response.text and "<style" not in response.text  # CSP: no inline


@pytest.mark.parametrize(
    ("path", "content_type"),
    [("/static/dashboard.js", "text/javascript"), ("/static/dashboard.css", "text/css")],
)
def test_dashboard_assets_are_served(client: TestClient, path: str, content_type: str) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)
    assert "Content-Security-Policy" in response.headers


def test_missing_asset_is_404(client: TestClient) -> None:
    assert client.get("/static/nope.js").status_code == 404


def test_dashboard_needs_no_key(auth_client: TestClient) -> None:
    assert auth_client.get("/dashboard").status_code == 200
    assert auth_client.get("/static/dashboard.js").status_code == 200
    assert auth_client.get("/metadata").status_code == 401


def test_api_routes_keep_their_headers(client: TestClient) -> None:
    assert "Content-Security-Policy" not in client.get("/health").headers
    assert "/dashboard" not in client.get("/openapi.json").json()["paths"]
