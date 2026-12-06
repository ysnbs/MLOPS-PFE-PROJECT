# Monitoring of the FireGuard API: Prometheus + Alertmanager + Grafana (kube-prometheus-stack),
# Loki (logs) + Alloy (log shipper), Pushgateway (drift job results). See docs/MONITORING.md.
# Laptop sizing: one replica of everything, 3-day retention, requests/limits on every container.

# Pod Security "restricted" (like staging/prod): every monitoring chart below runs non-root,
# read-only, without capabilities, with the RuntimeDefault seccomp profile, and Alloy reads logs
# through the Kubernetes API instead of hostPath mounts.
resource "kubernetes_namespace_v1" "monitoring" {
  metadata {
    name = "monitoring"
    labels = merge(local.part_of, {
      "app.kubernetes.io/component"        = "monitoring"
      "pod-security.kubernetes.io/enforce" = "restricted"
      "pod-security.kubernetes.io/warn"    = "restricted"
    })
  }
}

# node-exporter alone: it needs hostNetwork, hostPID and hostPath (/proc, /sys, /), which only
# the "privileged" level allows. Isolating it keeps "monitoring" at "restricted".
resource "kubernetes_namespace_v1" "node_exporter" {
  metadata {
    name = "node-exporter"
    labels = merge(local.part_of, {
      "app.kubernetes.io/component"        = "monitoring"
      "pod-security.kubernetes.io/enforce" = "privileged"
      "pod-security.kubernetes.io/warn"    = "baseline"
    })
  }
}

# Safety net for anything a chart renders without resources (e.g. a hook Job).
resource "kubernetes_limit_range_v1" "monitoring" {
  metadata {
    name      = "monitoring-limits"
    namespace = kubernetes_namespace_v1.monitoring.metadata[0].name
    labels    = local.part_of
  }
  spec {
    limit {
      type            = "Container"
      default_request = { cpu = "10m", memory = "32Mi" }
      default         = { cpu = "200m", memory = "256Mi" }
    }
  }
}

resource "helm_release" "kube_prometheus_stack" {
  name       = "kube-prometheus-stack"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "kube-prometheus-stack"
  version    = var.kube_prometheus_stack_chart_version
  namespace  = kubernetes_namespace_v1.monitoring.metadata[0].name

  values     = [file("${path.module}/values/kube-prometheus-stack.yaml")]
  wait       = true
  timeout    = 900
  depends_on = [kubernetes_namespace_v1.node_exporter, kubernetes_limit_range_v1.monitoring]
}

resource "helm_release" "loki" {
  name       = "loki"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "loki"
  version    = var.loki_chart_version
  namespace  = kubernetes_namespace_v1.monitoring.metadata[0].name

  values     = [file("${path.module}/values/loki.yaml")]
  wait       = true
  timeout    = 600
  depends_on = [kubernetes_limit_range_v1.monitoring]
}

resource "helm_release" "alloy" {
  name       = "alloy"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "alloy"
  version    = var.alloy_chart_version
  namespace  = kubernetes_namespace_v1.monitoring.metadata[0].name

  values  = [file("${path.module}/values/alloy.yaml")]
  wait    = true
  timeout = 300
  # Its Roles live in staging/prod; it pushes to Loki.
  depends_on = [kubernetes_namespace_v1.env, helm_release.loki]
}

resource "helm_release" "pushgateway" {
  name       = "pushgateway"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "prometheus-pushgateway"
  version    = var.pushgateway_chart_version
  namespace  = kubernetes_namespace_v1.monitoring.metadata[0].name

  values  = [file("${path.module}/values/pushgateway.yaml")]
  wait    = true
  timeout = 300
  # Its ServiceMonitor needs the CRDs installed by kube-prometheus-stack.
  depends_on = [helm_release.kube_prometheus_stack]
}

# The FireGuard dashboard, versioned in Git and loaded by Grafana's dashboard sidecar (label).
resource "kubernetes_config_map_v1" "fireguard_dashboard" {
  metadata {
    name      = "grafana-dashboard-fireguard-api"
    namespace = kubernetes_namespace_v1.monitoring.metadata[0].name
    labels    = merge(local.part_of, { grafana_dashboard = "1" })
  }
  data = {
    "fireguard-api.json" = file("${path.module}/dashboards/fireguard-api.json")
  }
}
