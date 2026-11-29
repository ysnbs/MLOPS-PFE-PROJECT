output "namespaces" {
  description = "Application namespaces."
  value       = sort([for ns in kubernetes_namespace_v1.env : ns.metadata[0].name])
}

output "argocd_ui" {
  description = "How to reach Argo CD."
  value       = "kubectl port-forward svc/argocd-server -n argocd 8081:443  ->  http://localhost:8081 (user admin)"
}

output "argocd_admin_password_command" {
  description = "PowerShell command printing the generated initial admin password."
  value       = "[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String((kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}')))"
}
