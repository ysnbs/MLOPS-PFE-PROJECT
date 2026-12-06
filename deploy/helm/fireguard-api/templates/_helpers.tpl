{{- define "fireguard-api.name" -}}
{{- .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "fireguard-api.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "fireguard-api.selectorLabels" -}}
app.kubernetes.io/name: {{ include "fireguard-api.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "fireguard-api.labels" -}}
{{ include "fireguard-api.selectorLabels" . }}
app.kubernetes.io/version: {{ .Values.image.tag | quote }}
app.kubernetes.io/part-of: fireguard
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}

{{/* Model version served by the image: "vN" -> "N", "dev" -> "dev" (as /metadata reports it). */}}
{{- define "fireguard-api.modelVersion" -}}
{{- .Values.image.tag | toString | trimPrefix "v" -}}
{{- end -}}

{{/* Torch threads = floor(limits.cpu), at least 1, unless .Values.torchThreads is set. */}}
{{- define "fireguard-api.torchThreads" -}}
{{- if .Values.torchThreads -}}
{{- .Values.torchThreads -}}
{{- else -}}
{{- $cpu := .Values.resources.limits.cpu | toString -}}
{{- $n := 1 -}}
{{- if hasSuffix "m" $cpu -}}
{{- $n = div (trimSuffix "m" $cpu | atoi) 1000 -}}
{{- else -}}
{{- $n = $cpu | float64 | floor | int -}}
{{- end -}}
{{- max $n 1 -}}
{{- end -}}
{{- end -}}

{{/* Drift job pods: their own name label, so the API's NetworkPolicy and Service never select them. */}}
{{- define "fireguard-api.driftSelectorLabels" -}}
app.kubernetes.io/name: {{ include "fireguard-api.name" . }}-drift
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "fireguard-api.driftLabels" -}}
{{ include "fireguard-api.driftSelectorLabels" . }}
app.kubernetes.io/component: drift
app.kubernetes.io/version: {{ .Values.image.tag | quote }}
app.kubernetes.io/part-of: fireguard
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}
