# The cluster is created by a separate root stack (infra/terraform/cluster), so these providers
# are configured from values that already exist at plan time (no provider-in-same-apply).
data "terraform_remote_state" "cluster" {
  backend = "local"
  config = {
    path = abspath("${path.module}/${var.cluster_state_path}")
  }
}

locals {
  kubeconfig_path = data.terraform_remote_state.cluster.outputs.kubeconfig_path
  kube_context    = data.terraform_remote_state.cluster.outputs.kube_context
}

provider "kubernetes" {
  config_path    = local.kubeconfig_path
  config_context = local.kube_context
}

provider "helm" {
  kubernetes = {
    config_path    = local.kubeconfig_path
    config_context = local.kube_context
  }
}
