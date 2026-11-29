variable "cluster_state_path" {
  description = "State file of the cluster stack (its outputs give the kubeconfig and context)."
  type        = string
  default     = "../cluster/terraform.tfstate"
}

variable "repo_url" {
  description = "Git repository Argo CD tracks (the only allowed source)."
  type        = string
  default     = "https://github.com/ysnbs/MLOPS-PFE-PROJECT.git"
}

variable "target_revision" {
  description = "Branch Argo CD tracks: the GitOps source of truth."
  type        = string
  default     = "main"
}

variable "argocd_chart_version" {
  description = "argo-cd chart version (argo-helm)."
  type        = string
  default     = "10.19.1"
}

variable "argocd_apps_chart_version" {
  description = "argocd-apps chart version (argo-helm); renders the bootstrap project and root app."
  type        = string
  default     = "2.0.10"
}

variable "sealed_secrets_chart_version" {
  description = "sealed-secrets chart version (bitnami/sealed-secrets); 2.22.0 = controller 0.41.2, matching kubeseal 0.41.2."
  type        = string
  default     = "2.22.0"
}

variable "environments" {
  description = "Application namespaces with their quota (sized for a CPU YOLO API on a laptop)."
  type = map(object({
    requests_cpu    = string
    requests_memory = string
    limits_cpu      = string
    limits_memory   = string
    pods            = number
  }))
  default = {
    # 1 replica + 1 surge pod during a rollout, with headroom
    staging = { requests_cpu = "2", requests_memory = "4Gi", limits_cpu = "6", limits_memory = "6Gi", pods = 6 }
    # 2 replicas + 1 surge pod
    prod = { requests_cpu = "3", requests_memory = "6Gi", limits_cpu = "8", limits_memory = "8Gi", pods = 8 }
  }
}
