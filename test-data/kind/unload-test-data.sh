#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
CONTEXT="${1:-${KUBECONFIG_CONTEXT:-}}"

KUBECTL=(kubectl)
if [[ -n "$CONTEXT" ]]; then
  KUBECTL+=(--context "$CONTEXT")
fi

"${KUBECTL[@]}" delete -f "$SCRIPT_DIR/20-crs.yaml" --ignore-not-found=true
"${KUBECTL[@]}" delete -f "$SCRIPT_DIR/10-crds.yaml" --ignore-not-found=true
"${KUBECTL[@]}" delete -f "$SCRIPT_DIR/00-namespaces.yaml" --ignore-not-found=true
