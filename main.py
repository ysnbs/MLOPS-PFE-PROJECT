"""Command-line entry point for the FireGuard pipeline.

Pipeline stages (run by `dvc repro`, see dvc.yaml):
  validate-data   dataset checks + frozen test set verification
  train           train YOLO, log to MLflow, write models/candidate
  evaluate        test-set accuracy at the alert threshold + CPU latency
  gate            quality gate; exits non-zero when the model is rejected

Other commands:
  ingest            download the Kaggle dataset into data/fireguard (bootstrap)
  clean-labels      drop degenerate (zero-size) boxes from the label files
  freeze-test-set   re-fingerprint the test split (deliberate test set change)
  register          register a gated candidate in the MLflow registry
  promote VERSION   point the champion alias at a registered version
  infer             run the candidate (or --weights) on --source
"""

import argparse

from src.config import DEFAULT_CONFIG_PATH, load_config

COMMANDS = (
    "ingest", "clean-labels", "freeze-test-set", "validate-data", "train", "evaluate", "gate",
    "register", "promote", "infer",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FireGuard fire/smoke detection pipeline")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("version", nargs="?", help="Model version for `promote`")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--source", help="Image, directory, or video for inference")
    parser.add_argument("--weights", help="Weights for evaluate/infer (default: candidate)")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(args.config)

    if args.command == "ingest":
        from src.data_prepare import prepare_from_config
        print(f"Dataset written to {prepare_from_config(config)}")
    elif args.command == "clean-labels":
        from src.data_prepare import clean_labels
        print(f"Cleaned {clean_labels(config['data']['dir'])} label files")
    elif args.command == "freeze-test-set":
        from src.data_checks import freeze_test_set
        freeze_test_set(config)
    elif args.command == "validate-data":
        from src.data_checks import validate_data
        validate_data(config, "reports/data_validation.json")
        print("Data validation passed.")
    elif args.command == "train":
        from src.train import train_model
        train_model(config, "reports/train.json")
    elif args.command == "evaluate":
        from src.evaluate import evaluate_model
        result = evaluate_model(config, "reports/eval.json", "reports/latency.json", args.weights)
        for name, values in result["eval"]["classes"].items():
            print(f"{name}: recall {values['recall']:.3f} precision {values['precision']:.3f} "
                  f"AP50 {values['ap50']:.3f}")
        print(f"mAP50 {result['eval']['map50']:.3f}  latency p95 {result['latency']['p95_ms']:.0f} ms")
    elif args.command == "gate":
        from src.gates import run_gate
        run_gate(config, "reports/gate.json")
    elif args.command == "register":
        from src.registry import register_candidate
        register_candidate(config)
    elif args.command == "promote":
        if not args.version:
            raise SystemExit("usage: python main.py promote VERSION")
        from src.registry import promote
        promote(config, args.version)
    elif args.command == "infer":
        if not args.source:
            raise SystemExit("--source is required for infer")
        from src.inference import run_inference
        run_inference(args.weights or "models/candidate/best.pt", args.source, config)


if __name__ == "__main__":
    main()
