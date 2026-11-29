locals {
  # Relative to this directory (the provisioners' working_dir): no quoting needed, which
  # differs between cmd.exe and /bin/sh.
  k3d_config = "../../k3d/cluster.yaml"
  kubeconfig = "kubeconfig.yaml"
  # Fingerprint of the k3d config without comment lines: editing a comment keeps the cluster.
  k3d_config_lines = split("\n", replace(file("${path.module}/${local.k3d_config}"), "\r", ""))
  k3d_config_hash  = sha256(join("\n", [for l in local.k3d_config_lines : l if !startswith(trimspace(l), "#")]))
}

# The cluster (1 server, 1 agent, registry, Traefik on :8080) is declared in the k3d config
# file; Terraform owns its lifecycle. Editing the config file replaces the cluster.
# Commands are plain `a || b` so they run under both cmd.exe (Windows) and /bin/sh.
resource "terraform_data" "cluster" {
  triggers_replace = [var.cluster_name, local.k3d_config_hash]

  input = {
    name       = var.cluster_name
    kubeconfig = abspath("${path.module}/${local.kubeconfig}")
  }

  # Idempotent: adopt a cluster that already exists under the same name.
  provisioner "local-exec" {
    working_dir = path.module
    command     = "k3d cluster get ${self.input.name} || k3d cluster create ${self.input.name} --config ${local.k3d_config}"
  }

  # Dedicated kubeconfig for the platform stack (independent of ~/.kube/config).
  provisioner "local-exec" {
    working_dir = path.module
    command     = "k3d kubeconfig write ${self.input.name} --output ${local.kubeconfig}"
  }

  provisioner "local-exec" {
    when    = destroy
    command = "k3d cluster delete ${self.input.name}"
  }
}
