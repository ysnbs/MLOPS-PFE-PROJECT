terraform {
  required_version = ">= 1.9.0"

  # No providers: the cluster is driven by the k3d CLI through terraform_data
  # (built in), because no k3d Terraform provider is actively maintained (see infra/README.md).
  # Local backend: state stays in this directory (gitignored).
  backend "local" {}
}
