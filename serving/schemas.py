"""Request/response models of the API (see contracts/model_contract.yaml)."""

from pydantic import BaseModel, Field


class Detection(BaseModel):
    xyxy: tuple[float, float, float, float] = Field(
        description="Box corners in pixels of the uploaded image"
    )
    confidence: float = Field(ge=0, le=1)
    class_id: int
    class_name: str


class PredictResponse(BaseModel):
    detections: list[Detection]
    alert: bool = Field(description="A detection reached the operating threshold")
    threshold: float
    image_width: int
    image_height: int
    inference_ms: float
    model_version: str


class Metadata(BaseModel):
    registered_model: str
    model_version: str
    sha256: str
    mlflow_run_id: str
    git_commit: str
    class_names: dict[int, str]
    imgsz: int
    confidence_threshold: float
    versions: dict[str, str] = Field(description="Library versions the model was trained with")
    auth_required: bool = Field(
        default=False, description="/predict and /metadata need the X-API-Key header"
    )


class Ready(BaseModel):
    ready: bool
    problems: list[str]
