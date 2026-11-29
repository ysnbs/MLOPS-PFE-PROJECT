variable "cluster_name" {
  description = "k3d cluster name (also metadata.name in infra/k3d/cluster.yaml)."
  type        = string
  default     = "fireguard"
}

variable "registry_host_port" {
  description = "Host port of the k3d registry (registries.create.hostPort in the k3d config)."
  type        = number
  default     = 5005
}

variable "ingress_host_port" {
  description = "Host port mapped to Traefik :80 on the k3d load balancer."
  type        = number
  default     = 8080
}
