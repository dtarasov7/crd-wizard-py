#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
CONTEXT="${1:-${KUBECONFIG_CONTEXT:-}}"

KUBECTL=(kubectl)
if [[ -n "$CONTEXT" ]]; then
  KUBECTL+=(--context "$CONTEXT")
fi

echo "Applying namespaces..."
"${KUBECTL[@]}" apply -f "$SCRIPT_DIR/00-namespaces.yaml"

echo "Applying CRDs..."
"${KUBECTL[@]}" apply -f "$SCRIPT_DIR/10-crds.yaml"

echo "Waiting for CRDs to become Established..."
"${KUBECTL[@]}" wait --for=condition=Established --timeout=60s \
  crd/widgets.lab.crd-wizard.example.com \
  crd/clustersettings.platform.crd-wizard.example.com \
  crd/runbooks.ops.crd-wizard.example.com

echo "Applying custom resources..."
"${KUBECTL[@]}" apply -f "$SCRIPT_DIR/20-crs.yaml"

event_name() {
  printf "%s.%s" "$1" "$2" \
    | tr '[:upper:]' '[:lower:]' \
    | tr -c 'a-z0-9.-' '-' \
    | sed 's/-*$//'
}

create_event() {
  local event_namespace="$1"
  local resource="$2"
  local object_namespace="$3"
  local object_name="$4"
  local api_version="$5"
  local kind="$6"
  local reason="$7"
  local type="$8"
  local message="$9"
  local uid
  local now
  local name
  local namespace_line=""

  if [[ -n "$object_namespace" ]]; then
    uid="$("${KUBECTL[@]}" -n "$object_namespace" get "$resource" "$object_name" -o jsonpath='{.metadata.uid}')"
    namespace_line="  namespace: $object_namespace"
  else
    uid="$("${KUBECTL[@]}" get "$resource" "$object_name" -o jsonpath='{.metadata.uid}')"
  fi

  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  name="$(event_name "$object_name" "$reason")"

  cat <<EOF | "${KUBECTL[@]}" apply -f -
apiVersion: v1
kind: Event
metadata:
  name: $name
  namespace: $event_namespace
  labels:
    app.kubernetes.io/part-of: crd-wizard-py
    crd-wizard-py/test-data: "true"
involvedObject:
  apiVersion: $api_version
  kind: $kind
  name: $object_name
$namespace_line
  uid: $uid
reason: $reason
message: "$message"
source:
  component: crd-wizard-test-data
firstTimestamp: "$now"
lastTimestamp: "$now"
count: 1
type: $type
EOF
}

echo "Creating UID-bound Events for resource detail views..."
create_event \
  crd-wizard-lab \
  widgets.lab.crd-wizard.example.com \
  crd-wizard-lab \
  api-gateway \
  lab.crd-wizard.example.com/v1alpha1 \
  Widget \
  Reconciled \
  Normal \
  "api-gateway reconciled successfully"

create_event \
  crd-wizard-lab \
  widgets.lab.crd-wizard.example.com \
  crd-wizard-lab \
  payments \
  lab.crd-wizard.example.com/v1alpha1 \
  Widget \
  BackendUnavailable \
  Warning \
  "payments has one ready replica out of three"

create_event \
  crd-wizard-ops \
  widgets.lab.crd-wizard.example.com \
  crd-wizard-ops \
  batch-worker \
  lab.crd-wizard.example.com/v1alpha1 \
  Widget \
  MaintenancePaused \
  Normal \
  "batch-worker is paused for maintenance"

create_event \
  crd-wizard-lab \
  clustersettings.platform.crd-wizard.example.com \
  "" \
  global-runtime \
  platform.crd-wizard.example.com/v1beta1 \
  ClusterSetting \
  PolicyApplied \
  Normal \
  "global runtime policy was applied"

create_event \
  crd-wizard-lab \
  clustersettings.platform.crd-wizard.example.com \
  "" \
  security-baseline \
  platform.crd-wizard.example.com/v1beta1 \
  ClusterSetting \
  AuditSinkUnavailable \
  Warning \
  "security baseline cannot reach the configured audit sink"

echo
echo "Test data loaded."
echo "Try: ./crd-wizard-py.py${CONTEXT:+ --context $CONTEXT}"
