"""Load the exported model: verify checksums, self-test against the contract, predict."""

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np
from PIL import Image

from src.contract import check_model_contract, load_contract
from src.paths import RELEASE
from src.utils import int_keys, load_card, read_json, sha256_file

from .schemas import Detection, Metadata
from .settings import Settings

logger = logging.getLogger(__name__)


class Detector(Protocol):
    names: dict[int, str]

    def predict(self, image: Image.Image) -> list[Detection]: ...


class YoloDetector:
    """Ultralytics YOLO on CPU; one prediction at a time (the model is not thread-safe)."""

    def __init__(self, weights: Path, imgsz: int, threshold: float, torch_threads: int) -> None:
        import torch
        from ultralytics import YOLO

        torch.set_num_threads(torch_threads)
        self.model = YOLO(str(weights), task="detect")
        self.names = int_keys(self.model.names)
        self.imgsz = imgsz
        self.threshold = threshold
        self._lock = threading.Lock()

    def predict(self, image: Image.Image) -> list[Detection]:
        with self._lock:
            result = self.model.predict(
                image, imgsz=self.imgsz, conf=self.threshold, device="cpu", verbose=False
            )[0]
        boxes = result.boxes
        xyxy = np.asarray(boxes.xyxy.cpu(), dtype=float).reshape(-1, 4)
        conf = np.asarray(boxes.conf.cpu(), dtype=float).reshape(-1)
        cls = np.asarray(boxes.cls.cpu()).astype(int).reshape(-1)
        return [
            Detection(xyxy=box, confidence=score, class_id=cid, class_name=self.names[cid])
            for box, score, cid in zip(xyxy.tolist(), conf.tolist(), cls.tolist(), strict=True)
        ]


@dataclass
class LoadedModel:
    detector: Detector | None
    metadata: Metadata | None
    problems: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return self.detector is not None and self.metadata is not None and not self.problems


def _read_metadata(settings: Settings) -> tuple[Metadata, Path]:
    """Metadata from release.json + model card; raises ValueError if the weights do not match."""
    release = read_json(settings.model_dir / RELEASE)
    card, weights = load_card(settings.model_dir)
    on_disk = sha256_file(weights)
    if not on_disk == release["sha256"] == card["sha256"]:
        raise ValueError(
            f"sha256 mismatch: weights {on_disk}, release.json {release['sha256']}, "
            f"model card {card['sha256']}"
        )
    metadata = Metadata(
        registered_model=release["registered_model"],
        model_version=str(release["version"]),
        sha256=on_disk,
        mlflow_run_id=release["mlflow_run_id"],
        git_commit=release["git_commit"],
        class_names=int_keys(release["class_names"]),
        imgsz=release["imgsz"],
        confidence_threshold=release["operating_threshold"],
        versions=card.get("versions", {}),
    )
    return metadata, weights


def _describe(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def load_model(settings: Settings) -> LoadedModel:
    """The model in settings.model_dir, or the reasons it cannot serve. Never raises."""
    try:
        metadata, weights = _read_metadata(settings)
    except Exception as error:  # missing/corrupt files: report, never load the weights
        return LoadedModel(None, None, [f"model files in {settings.model_dir}: {_describe(error)}"])

    try:
        detector = YoloDetector(
            weights, metadata.imgsz, metadata.confidence_threshold, settings.torch_threads
        )
        report = check_model_contract(detector.model, load_contract(settings.contract), [])
    except Exception as error:
        logger.exception("Model failed to load")
        return LoadedModel(None, metadata, [f"model load/self-test failed: {_describe(error)}"])

    problems = [f"contract: {problem}" for problem in report["problems"]]
    logger.info(
        "Loaded %s v%s (%s inputs checked, %d problems)",
        metadata.registered_model,
        metadata.model_version,
        report["inputs_checked"],
        len(problems),
    )
    return LoadedModel(detector, metadata, problems)
