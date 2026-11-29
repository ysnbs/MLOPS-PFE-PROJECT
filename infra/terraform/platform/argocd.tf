resource "helm_release" "argocd" {
  name       = "argocd"
  repository = "https://argoproj.github.io/argo-helm"
  chart      = "argo-cd"
  version    = var.argocd_chart_version
  namespace  = kubernetes_namespace_v1.argocd.metadata[0].name

  values  = [file("${path.module}/values/argocd.yaml")]
  wait    = true
  timeout = 600
}

# Bootstrap only: a project limited to Argo CD objects in the argocd namespace, and the root
# Application (app-of-apps) that syncs deploy/argocd/apps from Git. Everything below the root
# (the fireguard AppProject, the staging/prod Applications) is managed by Git, not Terraform.
# Rendered by the argocd-apps chart so no CRD has to exist at plan time.
resource "helm_release" "argocd_bootstrap" {
  name       = "argocd-bootstrap"
  repository = "https://argoproj.github.io/argo-helm"
  chart      = "argocd-apps"
  version    = var.argocd_apps_chart_version
  namespace  = kubernetes_namespace_v1.argocd.metadata[0].name

  values = [templatefile("${path.module}/values/argocd-bootstrap.yaml.tftpl", {
    repo_url        = var.repo_url
    target_revision = var.target_revision
  })]
  depends_on = [helm_release.argocd, kubernetes_namespace_v1.env, terraform_data.argocd_default_project]
}

# Lock down the built-in "default" AppProject (see the manifest for why server-side apply).
# kubectl instead of kubernetes_manifest, which needs the AppProject CRD at plan time.
resource "terraform_data" "argocd_default_project" {
  triggers_replace = [
    helm_release.argocd.metadata.revision, # re-applied after every Argo CD install/upgrade
    filesha256("${path.module}/manifests/argocd-default-project.yaml"),
  ]

  provisioner "local-exec" {
    working_dir = path.module
    environment = { KUBECONFIG = local.kubeconfig_path }
    command     = "kubectl --context ${local.kube_context} apply --server-side --force-conflicts --field-manager terraform -f manifests/argocd-default-project.yaml"
  }
}
