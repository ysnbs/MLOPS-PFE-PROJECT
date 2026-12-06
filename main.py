"""FireGuard command-line dispatcher; `dvc repro` runs the pipeline stages (see dvc.yaml)."""

import argparse

from src.config import DEFAULT_CONFIG_PATH, load_config

COMMANDS = {
    "ingest": "download the Kaggle dataset into data/fireguard (bootstrap)",
    "clean-labels": "clip boxes to the image, drop zero-size/malformed label rows",
    "freeze-test-set": "re-fingerprint the test split (deliberate test set change)",
    "validate-data": "stage: dataset checks + frozen test set verification",
    "train": "stage: train YOLO, log to MLflow, write models/candidate",
    "evaluate": "stage: test-set accuracy at the alert threshold + CPU latency",
    "gate": "stage: quality gate; exits non-zero when the model is rejected",
    "drift-reference": "stage: val-split feature rows of the candidate (drift baseline)",
    "register": "register a gated candidate in the MLflow registry",
    "promote": "point the champion alias at registered VERSION",
    "infer": "run the candidate (or --weights) on --source",
    "export-model": "copy a registered model (--ref champion|candidate|N|local) to build/model",
    "tune": "Optuna hyperparameter search on a train/val subset (--trials, --epochs, --study)",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="FireGuard fire/smoke detection pipeline",
        epilog="commands:\n" + "\n".join(f"  {k:<16} {v}" for k, v in COMMANDS.items()),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=COMMANDS, metavar="command")
    parser.add_argument("version", nargs="?", help="Model version for `promote`")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--source", help="Image, directory, or video for inference")
    parser.add_argument("--weights", help="Weights for evaluate/infer (default: candidate)")
    parser.add_argument("--ref", default="champion", help="Model for export-model")
    parser.add_argument("--trials", type=int, help="tune: number of trials (default: config)")
    parser.add_argument("--epochs", type=int, help="tune: epochs per trial (default: config)")
    parser.add_argument("--study", help="tune: study name (default: config)")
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

        validate_data(config)
        print("Data validation passed.")
    elif args.command == "train":
        from src.train import train_model

        train_model(config)
    elif args.command == "evaluate":
        from src.evaluate import evaluate_model

        result = evaluate_model(config, weights=args.weights)
        for name, values in result["eval"]["classes"].items():
            print(
                f"{name}: recall {values['recall']:.3f} precision {values['precision']:.3f} "
                f"AP50 {values['ap50']:.3f}"
            )
        latency_p95 = result["latency"]["p95_ms"]
        print(f"mAP50 {result['eval']['map50']:.3f}  latency p95 {latency_p95:.0f} ms")
    elif args.command == "gate":
        from src.gates import run_gate

        run_gate(config)
    elif args.command == "drift-reference":
        from src.drift_reference import build_reference

        build_reference(config)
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

        run_inference(config, args.source, args.weights)
    elif args.command == "export-model":
        from src.release import export_model

        release = export_model(config, args.ref)
        print(release["version"])
    elif args.command == "tune":
        from src.tuning import run_tuning

        run_tuning(config, trials=args.trials, epochs=args.epochs, study_name=args.study)


if __name__ == "__main__":
    main()
