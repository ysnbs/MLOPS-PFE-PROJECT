# Bitnami Sealed Secrets: SealedSecrets (ciphertext, safe in Git) are decrypted in-cluster into
# Secrets. Installed in kube-system as "sealed-secrets-controller", which are kubeseal's
# defaults, so `kubeseal` needs no --controller-* flags.
#
# Key durability: the private key is NOT managed here (it would land in the Terraform state).
# scripts/cluster.ps1 up restores it from C:\mlops\sealed-secrets\tls.{crt,key} into
# kube-system BEFORE this release is installed (the controller adopts any Secret labelled
# sealedsecrets.bitnami.com/sealed-secrets-key=active), or backs up the key the controller
# generated on the very first bring-up. See infra/README.md "Sealed Secrets".
resource "helm_release" "sealed_secrets" {
  name       = "sealed-secrets"
  repository = "https://bitnami.github.io/sealed-secrets"
  chart      = "sealed-secrets"
  version    = var.sealed_secrets_chart_version
  namespace  = "kube-system"

  values = [yamlencode({
    fullnameOverride = "sealed-secrets-controller"
    # No automatic key renewal: one long-lived key that the backup fully covers. Rotate on
    # purpose (new key, backup-key, re-seal) instead of every 30 days by default.
    keyrenewperiod = "0"
    resources = {
      requests = { cpu = "10m", memory = "32Mi" }
      limits   = { cpu = "200m", memory = "128Mi" }
    }
  })]
  wait    = true
  timeout = 300
}
