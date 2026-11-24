{{/* Names, labels and the pieces every pod shares (ADR 0017). */}}

{{- define "ab.name" -}}{{ .Release.Name }}{{- end -}}

{{- define "ab.labels" -}}
app.kubernetes.io/part-of: agent-builder
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{- define "ab.selector" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "ab.image" -}}
{{ .repository }}:{{ .tag }}
{{- end -}}

{{/* Which Secret holds what: the operator's, or the evaluation release's own. */}}
{{- define "ab.secret" -}}
{{- if .root.Values.evaluation.enabled -}}{{ .root.Release.Name }}-evaluation{{- else -}}{{ required (printf "%s.existingSecret is required (or evaluation.enabled)" .what) .name }}{{- end -}}
{{- end -}}

{{- define "ab.modelProxyTokenSecret" -}}
{{- if .Values.modelProxy.existingSecret -}}{{ .Values.modelProxy.existingSecret }}{{- else -}}{{ .Release.Name }}-model-proxy{{- end -}}
{{- end -}}

{{/* The baseline every container runs under: non-root, read-only, nothing extra. */}}
{{- define "ab.containerSecurity" -}}
securityContext:
  runAsNonRoot: true
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: { drop: [ALL] }
  seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{- define "ab.podSecurity" -}}
securityContext:
  runAsNonRoot: true
  seccompProfile: { type: RuntimeDefault }
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "ab.spread" -}}
{{- if .root.Values.topologySpread }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: topology.kubernetes.io/zone
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "ab.selector" . | nindent 8 }}
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "ab.selector" . | nindent 8 }}
{{- end }}
{{- end -}}

{{/* Settings the gateway and workers share: database, Temporal, S3, OpenBao, traces. */}}
{{- define "ab.commonEnv" -}}
{{ include "ab.commonEnvFor" (dict "root" . "queue" .Values.temporal.runsQueue) }}
{{- end -}}

{{/* The same, with the runs queue a process uses: a worker pool's own (#223). */}}
{{- define "ab.commonEnvFor" -}}
- name: AGENT_BUILDER_DATABASE_URL
  valueFrom: { secretKeyRef: { name: {{ include "ab.secret" (dict "root" .root "name" .root.Values.database.existingSecret "what" "database") }}, key: {{ .root.Values.database.urlKey }} } }
- name: TEMPORAL_ADDRESS
  value: {{ if .root.Values.evaluation.enabled }}{{ .root.Release.Name }}-temporal:7233{{ else }}{{ .root.Values.temporal.address | quote }}{{ end }}
- name: TEMPORAL_NAMESPACE
  value: {{ if .root.Values.evaluation.enabled }}default{{ else }}{{ .root.Values.temporal.namespace | quote }}{{ end }}
- name: AGENT_TASK_QUEUE
  value: {{ .queue | quote }}
- name: S3_ENDPOINT
  value: {{ if .root.Values.evaluation.enabled }}http://{{ .root.Release.Name }}-seaweedfs:8333{{ else }}{{ required "objectStorage.endpoint is required" .root.Values.objectStorage.endpoint | quote }}{{ end }}
- name: PAYLOAD_BUCKET
  value: {{ .root.Values.objectStorage.bucket | quote }}
- name: S3_ACCESS_KEY
  valueFrom: { secretKeyRef: { name: {{ include "ab.secret" (dict "root" .root "name" .root.Values.objectStorage.existingSecret "what" "objectStorage") }}, key: {{ .root.Values.objectStorage.accessKeyKey }} } }
- name: S3_SECRET_KEY
  valueFrom: { secretKeyRef: { name: {{ include "ab.secret" (dict "root" .root "name" .root.Values.objectStorage.existingSecret "what" "objectStorage") }}, key: {{ .root.Values.objectStorage.secretKeyKey }} } }
{{- with .root.Values.observability.otlpEndpoint }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ . | quote }}
{{- end }}
{{- end -}}

{{/* How a service authenticates to OpenBao (ADR 0017 §5, #231): its own role, with its
     projected ServiceAccount token; or one shared token from a Secret. */}}
{{- define "ab.openbaoRole" -}}
{{- if .root.Values.evaluation.enabled -}}{{ .root.Release.Name }}-{{ .service }}{{- else -}}{{ index .root.Values.openbao.kubernetes.roles .key }}{{- end -}}
{{- end -}}

{{- define "ab.openbaoEnv" -}}
- name: OPENBAO_ADDR
  value: {{ if .root.Values.evaluation.enabled }}http://{{ .root.Release.Name }}-openbao:8200{{ else }}{{ .root.Values.openbao.address | quote }}{{ end }}
{{- if eq .root.Values.openbao.auth "kubernetes" }}
- { name: OPENBAO_K8S_ROLE, value: {{ include "ab.openbaoRole" . | quote }} }
- { name: OPENBAO_K8S_MOUNT, value: {{ .root.Values.openbao.kubernetes.mount | quote }} }
- { name: OPENBAO_K8S_TOKEN_FILE, value: /var/run/secrets/openbao/token }
{{- else }}
- name: OPENBAO_TOKEN
  valueFrom: { secretKeyRef: { name: {{ include "ab.secret" (dict "root" .root "name" .root.Values.openbao.existingSecret "what" "openbao") }}, key: {{ .root.Values.openbao.tokenKey }} } }
{{- end }}
{{- end -}}

{{/* The projected ServiceAccount token OpenBao checks: short-lived, for OpenBao only. */}}
{{- define "ab.openbaoMount" -}}
{{- if eq .Values.openbao.auth "kubernetes" }}
- { name: openbao-token, mountPath: /var/run/secrets/openbao, readOnly: true }
{{- end }}
{{- end -}}

{{- define "ab.openbaoVolume" -}}
{{- if eq .Values.openbao.auth "kubernetes" }}
- name: openbao-token
  projected:
    sources:
      - serviceAccountToken:
          path: token
          audience: {{ .Values.openbao.kubernetes.audience }}
          expirationSeconds: 3600
{{- end }}
{{- end -}}

{{/* Where published versions' packages go (#235): the operator's, or evaluation's own. */}}
{{- define "ab.packageRegistry" -}}
{{- if .Values.packages.registry -}}{{ .Values.packages.registry }}
{{- else if .Values.evaluation.enabled -}}{{ .Release.Name }}-registry.{{ .Release.Namespace }}.svc.cluster.local:5000
{{- end -}}
{{- end -}}

{{- define "ab.packagesInsecure" -}}
{{- if or .Values.packages.insecure (and .Values.evaluation.enabled (not .Values.packages.registry)) -}}1{{- end -}}
{{- end -}}

{{/* The public key's setting: openbao://<key>, or the ConfigMap's file. */}}
{{- define "ab.packagePublicKey" -}}
{{- if eq .Values.sandbox.launcher.packagePublicKey "openbao" -}}openbao://{{ .Values.packages.signingKey }}{{- else -}}/etc/agent-builder/package.pub{{- end -}}
{{- end -}}

{{- define "ab.registryCredentials" -}}
{{- with .Values.packages.existingSecret }}
- name: AGENT_BUILDER_REGISTRY_USER
  valueFrom: { secretKeyRef: { name: {{ . }}, key: username } }
- name: AGENT_BUILDER_REGISTRY_PASSWORD
  valueFrom: { secretKeyRef: { name: {{ . }}, key: password } }
{{- end }}
{{- end -}}

{{/* Apps start only once the migrations Job has applied what their image expects. */}}
{{- define "ab.waitForMigrations" -}}
- name: wait-for-migrations
  image: {{ include "ab.image" .Values.images.platform }}
  imagePullPolicy: {{ .Values.images.platform.pullPolicy }}
  command: ["platform-db", "wait", "--timeout", {{ .Values.migrations.timeoutSeconds | quote }}]
  env:
    - name: AGENT_BUILDER_DATABASE_URL
      valueFrom: { secretKeyRef: { name: {{ include "ab.secret" (dict "root" . "name" .Values.database.existingSecret "what" "database") }}, key: {{ .Values.database.urlKey }} } }
  resources: { requests: { cpu: 10m, memory: 64Mi }, limits: { memory: 256Mi } }
  {{- include "ab.containerSecurity" . | nindent 2 }}
{{- end -}}
