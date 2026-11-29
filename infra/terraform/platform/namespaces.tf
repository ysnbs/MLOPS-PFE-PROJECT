locals {
  part_of = { "app.kubernetes.io/part-of" = "fireguard" }
}

resource "kubernetes_namespace_v1" "argocd" {
  metadata {
    name   = "argocd"
    labels = merge(local.part_of, { "app.kubernetes.io/component" = "gitops" })
  }
}

# Application namespaces. Pod Security Admission "restricted" is enforced: the API pod runs
# non-root, read-only, with no capabilities and the RuntimeDefault seccomp profile.
resource "kubernetes_namespace_v1" "env" {
  for_each = var.environments

  metadata {
    name = each.key
    labels = merge(local.part_of, {
      env                                  = each.key
      "pod-security.kubernetes.io/enforce" = "restricted"
      "pod-security.kubernetes.io/warn"    = "restricted"
    })
  }
}

resource "kubernetes_resource_quota_v1" "env" {
  for_each = var.environments

  metadata {
    name      = "fireguard-quota"
    namespace = kubernetes_namespace_v1.env[each.key].metadata[0].name
    labels    = local.part_of
  }
  spec {
    hard = {
      "requests.cpu"    = each.value.requests_cpu
      "requests.memory" = each.value.requests_memory
      "limits.cpu"      = each.value.limits_cpu
      "limits.memory"   = each.value.limits_memory
      pods              = each.value.pods
    }
  }
}

# Defaults for containers that set no resources, and a per-container ceiling.
resource "kubernetes_limit_range_v1" "env" {
  for_each = var.environments

  metadata {
    name      = "fireguard-limits"
    namespace = kubernetes_namespace_v1.env[each.key].metadata[0].name
    labels    = local.part_of
  }
  spec {
    limit {
      type            = "Container"
      default_request = { cpu = "500m", memory = "1Gi" }
      default         = { cpu = "2", memory = "2Gi" }
      max             = { cpu = "2", memory = "2Gi" }
    }
  }
}
