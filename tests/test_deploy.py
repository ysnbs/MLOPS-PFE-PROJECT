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


PLATFORM = ROOT / "infra" / "terraform" / "platform"
# Every kind the chart may render; the fireguard AppProject must allow exactly these.
CHART_KINDS = {
    ("apps", "Deployment"),
    ("", "Service"),
    ("", "ServiceAccount"),
    ("networking.k8s.io", "Ingress"),
    ("policy", "PodDisruptionBudget"),
    ("networking.k8s.io", "NetworkPolicy"),
    ("bitnami.com", "SealedSecret"),
}
RBAC_KINDS = {"Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding"}
# Where scripts/seal_secret.ps1 keeps the plaintext keys (outside the repo; absent in CI).
SECRETS_DIR = Path("C:/mlops/secrets")


def template_kinds() -> set[str]:
    return {
        m.group(1)
        for f in (CHART / "templates").glob("*.yaml")
        for m in re.finditer(r"(?m)^kind:\s*(\w+)", f.read_text(encoding="utf-8"))
    }


def test_project_allows_only_the_chart_kinds():
    spec = argo_objects("AppProject")["fireguard"]["spec"]
    allowed = {(k["group"], k["kind"]) for k in spec["namespaceResourceWhitelist"]}
    assert allowed == CHART_KINDS
    assert ("", "Secret") not in allowed  # the sealed-secrets controller creates the Secret
    assert spec["clusterResourceWhitelist"] == []


def test_chart_renders_networkpolicy_and_no_rbac():
    kinds = template_kinds()
    assert "NetworkPolicy" in kinds and "SealedSecret" in kinds
    assert not kinds & RBAC_KINDS
    assert kinds <= {kind for _, kind in CHART_KINDS}


def test_networkpolicy_is_default_deny_with_ingress_and_dns_only():
    template = (CHART / "templates" / "networkpolicy.yaml").read_text(encoding="utf-8")
    assert "- Ingress" in template and "- Egress" in template
    assert "port: 53" in template
    policy = load(CHART / "values.yaml")["networkPolicy"]
    assert policy["enabled"] is True
    assert policy["ingressController"]["podLabels"] == {"app.kubernetes.io/name": "traefik"}
    assert policy["dns"]["podLabels"] == {"k8s-app": "kube-dns"}


def test_api_key_is_a_mounted_file_not_an_env_value():
    template = (CHART / "templates" / "deployment.yaml").read_text(encoding="utf-8")
    assert "FIREGUARD_API_KEY_FILE" in template
    assert "readOnly: true" in template and "defaultMode: 0400" in template
    assert "secretKeyRef" not in template and "name: FIREGUARD_API_KEY\n" not in template
    assert load(CHART / "values.yaml")["apiKey"]["sealed"] == ""  # auth off unless sealed


@pytest.mark.parametrize("env", ENVS)
def test_env_values_carry_a_sealed_api_key(env):
    text = (CHART / f"values-{env}.yaml").read_text(encoding="utf-8")
    api_key = yaml.safe_load(text)["apiKey"]
    sealed = str(api_key["sealed"])
    # kubeseal --raw output: base64 of an RSA-4096-wrapped session key + AES-GCM payload.
    assert re.fullmatch(r"[A-Za-z0-9+/]+=*", sealed) and len(sealed) > 600
    assert api_key.get("secretName", "fireguard-api") == "fireguard-api"
    plaintext = SECRETS_DIR / f"fireguard-api-key-{env}.txt"
    if plaintext.exists():
        assert plaintext.read_text(encoding="utf-8").strip() not in text


def test_default_appproject_is_locked_down():
    manifest = PLATFORM / "manifests" / "argocd-default-project.yaml"
    project = load(manifest)
    assert project["kind"] == "AppProject" and project["metadata"]["name"] == "default"
    spec = project["spec"]
    assert spec["sourceRepos"] == [] and spec["destinations"] == []
    assert spec["clusterResourceWhitelist"] == []
    assert spec["namespaceResourceBlacklist"] == [{"group": "*", "kind": "*"}]
    assert "manifests/argocd-default-project.yaml" in (PLATFORM / "argocd.tf").read_text("utf-8")


def test_argocd_rbac_defaults_to_readonly():
    values = load(PLATFORM / "values" / "argocd.yaml")
    assert values["configs"]["rbac"]["policy.default"] == "role:readonly"


def test_platform_components_have_requests_and_limits():
    values = load(PLATFORM / "values" / "argocd.yaml")
    for component in ("controller", "server", "repoServer", "redis", "redisSecretInit"):
        resources = values[component]["resources"]
        assert resources["requests"] and resources["limits"], component
    sealed_secrets = (PLATFORM / "sealed-secrets.tf").read_text(encoding="utf-8")
    assert "requests" in sealed_secrets and "limits" in sealed_secrets
