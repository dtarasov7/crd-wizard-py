# CRD Wizard Py

[![Version](https://img.shields.io/badge/version-1.0.0-blue.svg)](CHANGELOG.md)

CRD Wizard Py is a single-file Python 3.8+ terminal UI for browsing Kubernetes Custom Resource Definitions and their Custom Resources.

The tool intentionally uses only the Python standard library and `kubectl`, so it works with existing kubeconfig files, contexts, and authentication plugins without installing Python packages.

## Features

- CRD catalog with filtering and refresh.
- OpenAPI v3 schema exploration as an expandable tree.
- Custom Resource instance browsing.
- Resource inspection as a tree, formatted JSON, and related Events.
- Navigation through nested resource structures.
- Multi-cluster workflow through kubeconfig contexts.
- k9s integration with a generated plugin snippet and optional in-app launch.

## Requirements

- Python 3.8 or newer.
- `kubectl` available in `PATH`.
- A valid kubeconfig or in-environment Kubernetes access.
- Optional: `k9s` for direct integration.

No third-party Python dependencies are required.

## Usage

Run the TUI:

```bash
./crd-wizard-py.py
```

Use a specific kubeconfig or context:

```bash
./crd-wizard-py.py --kubeconfig ~/.kube/config --context my-cluster
```

Start focused on a CRD or Kind:

```bash
./crd-wizard-py.py --crd alertmanagers.monitoring.coreos.com
./crd-wizard-py.py --kind Alertmanager
```

Skip instance counting in the catalog for faster startup on large clusters:

```bash
./crd-wizard-py.py --no-counts
```

## Keyboard Shortcuts

- `j` / `k` or arrow keys: move selection.
- `Enter`: open item or expand/collapse tree node.
- `Space`: expand/collapse tree node.
- `Tab`, `h`, `l`, left/right arrows: switch tabs.
- `/`: filter CRDs.
- `r`: refresh current list.
- `b` or `Esc`: go back.
- `c`: switch cluster context.
- `i`: show cluster information.
- `K`: launch `k9s` for the current context/resource when available.
- `p`: show k9s plugin YAML.
- `?`: toggle full help.
- `q` or `Ctrl+C`: quit.

## k9s Integration

Print a plugin snippet:

```bash
./crd-wizard-py.py --print-k9s-plugin
```

Example plugin:

```yaml
plugins:
  crd-wizard-py:
    shortCut: Shift-W
    description: CRD Wizard Py
    dangerous: false
    scopes:
      - crds
    command: python3
    background: false
    confirm: false
    args:
      - /path/to/crd-wizard-py.py
      - --kind
      - $COL-KIND
```

## Test Data

Ready-to-load kind test data is available in `test-data/kind/`.

```bash
kind create cluster --name crd-wizard-lab --config test-data/kind/kind-two-node.yaml
test-data/kind/load-test-data.sh kind-crd-wizard-lab
./crd-wizard-py.py --context kind-crd-wizard-lab
```

See `test-data/kind/README-ru.md` for the full checklist of TUI modes to verify.

## Notes

CRD Wizard Py uses `kubectl -o json` as its Kubernetes API transport. This keeps the implementation portable and avoids dependencies on the Kubernetes Python client.

For clusters with many CRDs or slow API responses, use `--no-counts` to avoid counting Custom Resource instances during catalog loading.

## Author

**Tarasov Dmitry**
- Email: dtarasov7@gmail.com

## Attribution
Parts of this code were generated with assistance
