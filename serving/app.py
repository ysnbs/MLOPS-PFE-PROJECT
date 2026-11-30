"""FastAPI app: liveness, readiness, model metadata, fire/smoke prediction and a live dashboard.

Run: uvicorn --factory serving.app:create_app. Everything app-wide (middleware,
instrumentation) belongs in create_app; the routes live on `router`.
"""

import hmac
import io
import logging
import time
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    Security,
    UploadFile,
)
from fastapi.responses import FileResponse
from fastapi.security import APIKeyHeader
from PIL import Image, ImageOps, UnidentifiedImageError

from .model import LoadedModel, load_model
from .schemas import Metadata, PredictResponse, Ready
from .settings import MIB, Settings

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "BMP"}
MULTIPART_OVERHEAD = MIB  # body limit = file limit + room for multipart headers/boundaries

# The dashboard: static HTML/JS/CSS shipped inside the package (works on a read-only FS).
STATIC_DIR = Path(__file__).parent / "static"
STATIC_PREFIX = "/static"
DASHBOARD_PATH = "/dashboard"
# Self-hosted only (no CDN; the cluster blocks egress), no inline script/style.
DASHBOARD_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob: mediastream:; "
        "connect-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

# Ultralytics (imported later, when the model loads) replaces PIL.Image.open with a wrapper
# that, on undecodable input, pip-installs and loads a HEIF plugin. Uploads are untrusted,
# so they are decoded with PIL's own opener, captured here before Ultralytics is imported.
if Image.open.__module__ != Image.__name__:
    raise ImportError("serving.app must be imported before ultralytics (PIL.Image.open is patched)")
pil_open = Image.open

logger = logging.getLogger(__name__)
router = APIRouter()


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_ready_model(request: Request) -> LoadedModel:
    model: LoadedModel = request.app.state.model
    if not model.ready:
        raise HTTPException(503, detail={"ready": False, "problems": model.problems})
    return model


SettingsDep = Annotated[Settings, Depends(get_settings)]
ReadyModelDep = Annotated[LoadedModel, Depends(get_ready_model)]

API_KEY_HEADER = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,  # missing header -> our 401 below, and no check at all when auth is off
    description="Required when the server has FIREGUARD_API_KEY(_FILE) set",
)


def require_api_key(
    settings: SettingsDep, key: Annotated[str | None, Security(API_KEY_HEADER)]
) -> None:
    """401 unless the X-API-Key header matches the configured key (no-op when none is set)."""
    if settings.api_key is None:
        return
    if key is None or not hmac.compare_digest(key.encode(), settings.api_key.encode()):
        raise HTTPException(
            401, detail="missing or invalid API key", headers={"WWW-Authenticate": "APIKey"}
        )


# Routes that need the key; /health and /ready stay open for the kubelet probes.
AUTHENTICATED = [Depends(require_api_key)]


def too_large(what: str) -> HTTPException:
    return HTTPException(413, detail=f"{what} too large")


def decode_image(data: bytes) -> Image.Image:
    """An RGB image from upload bytes (pixel limit: Image.MAX_IMAGE_PIXELS, set in create_app)."""
    try:
        with pil_open(io.BytesIO(data)) as probe:
            if probe.format not in ALLOWED_FORMATS:
                raise HTTPException(415, detail=f"unsupported image format {probe.format}")
            probe.verify()
        image = pil_open(io.BytesIO(data))
        image.load()
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        raise too_large("image") from error
    except UnidentifiedImageError as error:
        raise HTTPException(415, detail="not an image (JPEG, PNG, WEBP or BMP)") from error
    except (OSError, SyntaxError, ValueError) as error:
        raise HTTPException(400, detail=f"corrupt image: {error}") from error
    return ImageOps.exif_transpose(image).convert("RGB")


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process answers (the model may still be unusable)."""
    return {"status": "ok"}


@router.get("/ready", responses={503: {"model": Ready}})
def ready(request: Request, response: Response) -> Ready:
    """Readiness: the verified model loaded and passed its contract self-test."""
    model: LoadedModel = request.app.state.model
    if not model.ready:
        response.status_code = 503
    return Ready(ready=model.ready, problems=model.problems)


@router.get("/metadata", dependencies=AUTHENTICATED, responses={401: {}, 503: {}})
def metadata(model: ReadyModelDep, settings: SettingsDep) -> Metadata:
    return model.metadata.model_copy(update={"auth_required": settings.api_key is not None})


@router.post("/predict", dependencies=AUTHENTICATED, responses={401: {}, 413: {}, 415: {}, 503: {}})
def predict(file: UploadFile, model: ReadyModelDep, settings: SettingsDep) -> PredictResponse:
    """Detect fire and smoke in one JPEG/PNG/WEBP/BMP image."""
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise too_large("file")
    image = decode_image(data)

    start = time.perf_counter()
    detections = model.detector.predict(image)
    inference_ms = (time.perf_counter() - start) * 1000

    threshold = model.metadata.confidence_threshold
    return PredictResponse(
        detections=detections,
        alert=any(d.confidence >= threshold for d in detections),
        threshold=threshold,
        image_width=image.width,
        image_height=image.height,
        inference_ms=round(inference_ms, 2),
        model_version=model.metadata.model_version,
    )


@router.get(DASHBOARD_PATH, include_in_schema=False)
def dashboard() -> FileResponse:
    """Live camera page: the browser captures frames and POSTs them to /predict.

    No API key here: the page is static and holds no secrets; the user types the key in it.
    """
    return FileResponse(STATIC_DIR / "dashboard.html", media_type="text/html")


async def dashboard_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Strict CSP and friends on the dashboard and its assets (not on /docs, which uses a CDN)."""
    response = await call_next(request)
    path = request.url.path
    if path == DASHBOARD_PATH or path.startswith(STATIC_PREFIX + "/"):
        response.headers.update(DASHBOARD_HEADERS)
    return response


def create_app(
    settings: Settings | None = None, loader: Callable[[Settings], LoadedModel] = load_model
) -> FastAPI:
    settings = settings or Settings.from_env()
    # uvicorn only configures its own loggers; give the app's an INFO handler too.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    Image.MAX_IMAGE_PIXELS = settings.max_pixels
    warnings.simplefilter("error", Image.DecompressionBombWarning)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.model = loader(settings)
        if app.state.model.ready:
            logger.info("Model ready: v%s", app.state.model.metadata.model_version)
        else:
            logger.error("Model NOT ready: %s", "; ".join(app.state.model.problems))
        yield

    app = FastAPI(
        title="FireGuard API",
        lifespan=lifespan,
        # Rejects a larger Content-Length up front and counts streamed bytes (413).
        max_body_size=settings.max_upload_bytes + MULTIPART_OVERHEAD,
    )
    app.state.settings = settings
    app.include_router(router)
    app.frontend(STATIC_PREFIX, directory=STATIC_DIR, fallback=None)
    app.middleware("http")(dashboard_headers)
    return app
