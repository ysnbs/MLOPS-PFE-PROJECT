"""Export a model to build/model for the API container image.

The exported directory holds the weights, their model card and release.json
(the facts the API serves on /metadata). Registry models are downloaded from
the version's source and checksummed against the registry tag and the card,
so the image provably contains the file that passed the quality gate.

The drift reference (drift_reference.csv, built by the drift_reference stage for these exact
weights) is exported next to them when it exists; its sha256 goes into release.json and the
drift image (Dockerfile target `drift`) ships it. Versions registered before the reference
existed export without one (warning): their drift image cannot be built.
"""

import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .drift_reference import verified_reference
from .paths import BUILD_MODEL_DIR, CANDIDATE_DIR, DRIFT_REFERENCE, MODEL_CARD, RELEASE
from .tracking import registry_client
from .utils import load_card, sha256_file, write_json

LOCAL_REF = "local"
LOCAL_VERSION = "dev"


def _registry_version(config: dict[str, Any], ref: str) -> Any:
    """The registered model version for an alias (champion/candidate) or a version number."""
    settings = config["mlflow"]
    client = registry_client(config)
    name = settings["registered_model"]
    aliases = {"champion": settings["champion_alias"], "candidate": settings["candidate_alias"]}
    if ref in aliases:
        return client.get_model_version_by_alias(name, aliases[ref])
    if ref.isdigit():
        return client.get_model_version(name, ref)
    raise SystemExit(f"Unknown --ref {ref!r}: use champion, candidate, a version number or local")


def _write_export(
    out_dir: Path,
    card: dict[str, Any],
    weights: Path,
    release: dict[str, Any],
    reference: Path | None,
) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    # copyfile, not copy2: the DVC cache is read-only, and copying its mode would make
    # the next export's rmtree fail on Windows.
    shutil.copyfile(weights, out_dir / card["weights"])
    if reference is not None:
        shutil.copyfile(reference, out_dir / DRIFT_REFERENCE)
    write_json(out_dir / MODEL_CARD, card)
    write_json(out_dir / RELEASE, release)


def _no_reference(why: str) -> None:
    print(f"warning: exporting without a drift reference ({why}); no drift image for this model")


def export_model(
    config: dict[str, Any], ref: str, out_dir: str | Path = BUILD_MODEL_DIR
) -> dict[str, Any]:
    """Copy the model `ref` (champion|candidate|N|local) to `out_dir`; returns release.json."""
    out_dir = Path(out_dir)
    release = {
        "registered_model": config["mlflow"]["registered_model"],
        "ref": ref,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }

    if ref == LOCAL_REF:
        card, weights = load_card(CANDIDATE_DIR)
        on_disk = sha256_file(weights)
        if on_disk != card["sha256"]:
            raise SystemExit(f"Refusing to export: {weights} sha256 {on_disk} != model card.")
        try:
            reference = verified_reference(on_disk)
        except ValueError as error:
            reference = None
            _no_reference(str(error))
        release |= {
            "version": LOCAL_VERSION,
            "git_commit": card["git"]["commit"],
            "operating_threshold": float(config["evaluation"]["confidence"]),
        }
        release |= _card_facts(card, on_disk, reference)
        _write_export(out_dir, card, weights, release, reference)
        return release

    from mlflow.artifacts import download_artifacts

    version = _registry_version(config, ref)
    tags = version.tags
    if "operating_threshold" not in tags:
        raise SystemExit(
            f"Refusing to export v{version.version}: registry tag operating_threshold is missing."
        )
    with tempfile.TemporaryDirectory() as tmp:
        local_dir = download_artifacts(artifact_uri=version.source, dst_path=tmp)
        card, weights = load_card(local_dir)
        on_disk = sha256_file(weights)
        if len({on_disk, tags.get("sha256"), card["sha256"]}) != 1:
            raise SystemExit(
                f"Refusing to export v{version.version}: sha256 of the downloaded weights "
                f"({on_disk}), registry tag ({tags.get('sha256')}) and model card "
                f"({card['sha256']}) differ."
            )
        reference = Path(local_dir) / DRIFT_REFERENCE
        expected = tags.get("drift_reference_sha256")
        if expected is None:
            reference = None
            _no_reference(f"v{version.version} has no drift_reference_sha256 tag")
        elif not reference.exists() or sha256_file(reference) != expected:
            raise SystemExit(
                f"Refusing to export v{version.version}: {DRIFT_REFERENCE} is missing or does "
                f"not match the registry tag drift_reference_sha256 ({expected})."
            )
        release |= {
            "version": str(version.version),
            "git_commit": tags.get("git_commit", card["git"]["commit"]),
            "operating_threshold": float(tags["operating_threshold"]),
        }
        release |= _card_facts(card, on_disk, reference)
        _write_export(out_dir, card, weights, release, reference)
    return release


def _card_facts(card: dict[str, Any], sha256: str, reference: Path | None) -> dict[str, Any]:
    return {
        "sha256": sha256,
        "mlflow_run_id": card["mlflow_run_id"],
        "class_names": card["class_names"],
        "imgsz": card["imgsz"],
        "drift_reference_sha256": sha256_file(reference) if reference else None,
    }
