"""Every file and directory the pipeline reads or writes (absolute, under the repo root)."""

from .config import ROOT_DIR

CANDIDATE_DIR = ROOT_DIR / "models" / "candidate"
MODEL_CARD = "model_card.json"  # file name inside a model directory
RELEASE = "release.json"  # file name inside an exported (servable) model directory
# Drift reference (feature rows of the val split): file name next to an exported model.
DRIFT_REFERENCE = "drift_reference.csv"

REPORTS_DIR = ROOT_DIR / "reports"
DATA_VALIDATION_REPORT = REPORTS_DIR / "data_validation.json"
TRAIN_REPORT = REPORTS_DIR / "train.json"
EVAL_REPORT = REPORTS_DIR / "eval.json"
LATENCY_REPORT = REPORTS_DIR / "latency.json"
GATE_REPORT = REPORTS_DIR / "gate.json"
TUNING_REPORT = REPORTS_DIR / "tuning.json"
DRIFT_REFERENCE_CSV = REPORTS_DIR / DRIFT_REFERENCE
DRIFT_REFERENCE_REPORT = REPORTS_DIR / "drift_reference.json"
# Plots shown in the pull-request report; DVC outputs so a cached stage still has them.
TRAIN_PLOTS = REPORTS_DIR / "plots" / "train"
EVAL_PLOTS = REPORTS_DIR / "plots" / "eval"

CONTRACT = ROOT_DIR / "contracts" / "model_contract.yaml"

EVAL_DIR = ROOT_DIR / "runs" / "eval"
EVAL_NAME = "candidate"
TUNE_DIR = ROOT_DIR / "runs" / "tune"
BUILD_MODEL_DIR = ROOT_DIR / "build" / "model"
