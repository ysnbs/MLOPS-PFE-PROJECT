output "kubeconfig_path" {
  description = "Kubeconfig written for this cluster (read by the platform stack)."
  value       = terraform_data.cluster.output.kubeconfig
}

output "kube_context" {
  description = "Context name in the kubeconfig."
  value       = "k3d-${terraform_data.cluster.output.name}"
}

output "registry_push" {
  description = "Registry address for docker push from the host."
  value       = "localhost:${var.registry_host_port}"
}

output "registry_in_cluster" {
  description = "Registry address the k3d nodes pull from (image.repository prefix in the Helm values)."
  value       = "fireguard-registry:${var.registry_host_port}"
}

output "ingress_url" {
  description = "Traefik ingress on the host (send the env Host header, e.g. staging.fireguard.localhost)."
  value       = "http://localhost:${var.ingress_host_port}"
}
