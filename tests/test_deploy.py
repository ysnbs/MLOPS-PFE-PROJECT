"""GitOps manifests: env values, Argo CD project/applications and chart hardening (YAML only)."""

import json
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
    ("monitoring.coreos.com", "ServiceMonitor"),
    ("monitoring.coreos.com", "PrometheusRule"),
    ("batch", "CronJob"),
    ("", "PersistentVolumeClaim"),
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


# --- monitoring ---------------------------------------------------------------------------


def test_metrics_port_is_separate_and_only_open_to_prometheus():
    values = load(CHART / "values.yaml")
    assert values["metrics"]["port"] != 8000
    deployment = (CHART / "templates" / "deployment.yaml").read_text(encoding="utf-8")
    assert "FIREGUARD_METRICS_PORT" in deployment and "name: metrics" in deployment
    ingress = (CHART / "templates" / "ingress.yaml").read_text(encoding="utf-8")
    assert "name: http" in ingress and "metrics" not in ingress
    policy = (CHART / "templates" / "networkpolicy.yaml").read_text(encoding="utf-8")
    assert "port: metrics" in policy and ".Values.monitoring.namespace" in policy
    assert values["monitoring"]["namespace"] == "monitoring"
    assert values["monitoring"]["prometheusPodLabels"] == {"app.kubernetes.io/name": "prometheus"}


def test_monitoring_objects_are_opt_in_and_on_in_both_envs():
    assert load(CHART / "values.yaml")["monitoring"]["enabled"] is False  # CRDs may be absent
    assert load(CHART / "values.yaml")["drift"]["enabled"] is False  # needs the drift image
    for env in ENVS:
        assert load(CHART / f"values-{env}.yaml")["monitoring"]["enabled"] is True


def test_alert_thresholds_come_from_values():
    template = (CHART / "templates" / "prometheusrule.yaml").read_text(encoding="utf-8")
    compared = re.findall(r"(?:[<>]=?|==)\s*([0-9][0-9.]*)", template)
    assert set(compared) <= {"0", "1"}, compared  # only "== 0", "== 1", "> 0" literals
    alerts = load(CHART / "values.yaml")["monitoring"]["alerts"]
    for key in alerts:
        if key != "enabled":
            assert f"$a.{key}." in template, key


def test_drift_job_is_restricted_and_isolated():
    template = (CHART / "templates" / "drift-cronjob.yaml").read_text(encoding="utf-8")
    for setting in (
        "readOnlyRootFilesystem: true",
        "runAsNonRoot: true",
        "allowPrivilegeEscalation: false",
        'drop: ["ALL"]',
        "automountServiceAccountToken: false",
        "type: RuntimeDefault",
        "kind: NetworkPolicy",
        "- Egress",
        "concurrencyPolicy: Forbid",
    ):
        assert setting in template, setting
    drift = load(CHART / "values.yaml")["drift"]
    assert drift["resources"]["requests"] and drift["resources"]["limits"]
    assert drift["image"]["tag"] == ""  # default: the API's tag = the same model version
    helpers = (CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    assert '{{ include "fireguard-api.name" . }}-drift' in helpers  # not selected as API pods


DASHBOARD = PLATFORM / "dashboards" / "fireguard-api.json"
SERVING = ROOT / "serving"


def test_dashboard_uses_provisioned_datasources_and_real_metrics():
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    assert dashboard["uid"] == "fireguard-api"
    sources = (SERVING / "metrics.py").read_text("utf-8") + (SERVING / "drift.py").read_text(
        "utf-8"
    )
    exprs = []
    for panel in dashboard["panels"]:
        if panel["type"] == "row":
            continue
        assert panel["datasource"]["uid"] in {"prometheus", "loki"}, panel["title"]
        exprs += [target["expr"] for target in panel["targets"]]
    names = {m for e in exprs for m in re.findall(r"fireguard_[a-z_]+", e)}
    assert names
    for name in names:
        base = re.sub(r"_(total|bucket|sum|count)$", "", name)
        assert f'"{base}"' in sources, f"dashboard uses {name}, not defined in serving/"


def test_monitoring_stack_is_pinned_and_sized():
    variables = (PLATFORM / "variables.tf").read_text(encoding="utf-8")
    for chart in ("kube_prometheus_stack", "loki", "alloy", "pushgateway"):
        assert re.search(
            rf'variable "{chart}_chart_version"[^}}]*default\s*=\s*"\d+\.\d+\.\d+"', variables
        )
    kps = load(PLATFORM / "values" / "kube-prometheus-stack.yaml")
    assert kps["prometheus"]["prometheusSpec"]["retention"]
    for component in (
        kps["prometheus"]["prometheusSpec"],
        kps["alertmanager"]["alertmanagerSpec"],
        kps["prometheusOperator"],
        kps["grafana"],
        kps["kube-state-metrics"],
        kps["prometheus-node-exporter"],
        load(PLATFORM / "values" / "loki.yaml")["singleBinary"],
        load(PLATFORM / "values" / "alloy.yaml")["alloy"],
        load(PLATFORM / "values" / "pushgateway.yaml"),
    ):
        assert component["resources"]["requests"] and component["resources"]["limits"]
    assert "adminPassword" not in kps["grafana"]  # generated in-cluster, never in Git
    assert kps["alertmanager"]["config"]["route"]["receiver"] == "null"
