"""GitOps manifests: env values, Argo CD project/applications and chart hardening (YAML only)."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy" / "helm" / "fireguard-api"
APPS = ROOT / "deploy" / "argocd" / "apps"
REPO = "https://github.com/ysnbs/MLOPS-PFE-PROJECT.git"
ENVS = ("staging", "prod")
CHART_PATH = "deploy/helm/fireguard-api"


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def argo_objects(kind: str) -> dict[str, dict]:
    docs = [
        d for f in sorted(APPS.glob("*.yaml")) for d in yaml.safe_load_all(f.read_text("utf-8"))
    ]
    return {d["metadata"]["name"]: d for d in docs if d and d.get("kind") == kind}


@pytest.mark.parametrize("env", ENVS)
def test_env_values_pin_an_image(env):
    image = load(CHART / f"values-{env}.yaml")["image"]
    assert image["repository"].endswith("/fireguard-api")
    assert re.fullmatch(r"v\d+|dev", str(image["tag"]))


@pytest.mark.parametrize("env", ENVS)
def test_applications_track_main_into_their_namespace(env):
    app = argo_objects("Application")[f"fireguard-{env}"]
    spec = app["spec"]
    assert app["metadata"]["namespace"] == "argocd"
    assert spec["project"] == "fireguard"
    assert spec["source"]["repoURL"] == REPO
    assert spec["source"]["targetRevision"] == "main"
    assert spec["source"]["path"] == CHART_PATH
    assert spec["source"]["helm"]["valueFiles"] == [f"values-{env}.yaml"]
    assert (CHART / f"values-{env}.yaml").exists()
    assert spec["destination"]["namespace"] == env
    assert spec["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}
    assert "CreateNamespace=false" in spec["syncPolicy"]["syncOptions"]


def test_project_only_allows_staging_and_prod():
    spec = argo_objects("AppProject")["fireguard"]["spec"]
    assert spec["sourceRepos"] == [REPO]
    assert sorted(d["namespace"] for d in spec["destinations"]) == sorted(ENVS)
    assert {d["server"] for d in spec["destinations"]} == {"https://kubernetes.default.svc"}
    assert spec["clusterResourceWhitelist"] == []


def test_deployment_is_hardened():
    template = (CHART / "templates" / "deployment.yaml").read_text(encoding="utf-8")
    for setting in (
        "readOnlyRootFilesystem: true",
        "runAsNonRoot: true",
        "allowPrivilegeEscalation: false",
        'drop: ["ALL"]',
        "automountServiceAccountToken: false",
        "type: RuntimeDefault",
    ):
        assert setting in template, setting
