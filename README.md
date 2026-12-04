# CRD Wizard Py

[![Version](https://img.shields.io/badge/version-1.1.0-blue.svg)](CHANGELOG.md)

CRD Wizard Py is a single-file Python 3.8+ terminal UI for browsing Kubernetes Custom Resource Definitions and their Custom Resources.

The tool intentionally uses only the Python standard library and `kubectl`, so it works with existing kubeconfig files, contexts, and authentication plugins without installing Python packages.

## Features

- CRD catalog with live regex filtering, paging, and source-specific loading and error messages.
- UTF-8 JSON export and offline browsing for translated CRD descriptions.
- Color-coded OpenAPI v3 schema tree with shortcuts to expand or collapse an entire branch.
- Custom Resource instance browsing.
- Resource inspection as a tree, formatted JSON, and related Events.
- Navigation through nested resource structures.
- Multi-cluster workflow through kubeconfig contexts.
- k9s integration with a generated plugin snippet and optional in-app launch.

## Requirements

- Python 3.8 or newer.
- For cluster access, `kubectl` in `PATH` and access to Kubernetes.
- Optional: `k9s` for direct integration.

Browsing CRDs uses only the Python standard library. The optional translation feature uses CTranslate2 and SentencePiece.

## Usage

Run the TUI:

```bash
./crd-wizard.py
```

Use a specific kubeconfig or context:

```bash
./crd-wizard.py --kubeconfig ~/.kube/config --context my-cluster
```

Start focused on a CRD or Kind:

```bash
./crd-wizard.py --crd alertmanagers.monitoring.coreos.com
./crd-wizard.py --kind Alertmanager
```

Skip instance counting in the catalog for faster startup on large clusters:

```bash
./crd-wizard.py --no-counts
```

## Export and browse CRDs offline

Export every CRD from the selected context to a new UTF-8 JSON file.

```bash
./crd-wizard.py --context my-cluster --export-crds crds.json
```

Translate the schema `description` fields with a separate program. Keep the Kubernetes list shape and field names, then open the translated copy.

```bash
./crd-wizard.py --crds-file crds-ru.json
```

File mode works without `kubectl`. Browse schemas and CRD JSON, and press `r` to reread the file. Instances are available in cluster mode.

## Translate descriptions in the TUI

Keep the `nllb-600m-ct2` and `opus-en-ru-ct2` model directories next to `crd-wizard.py`. From the project directory, install the optional packages locally using the same Python interpreter that runs the TUI.

```bash
python3 -m pip install --no-index --find-links=./offline_packages --target ./.translation-libs ctranslate2 sentencepiece
```

By default the TUI looks for `.translation-libs` and both model directories next to the script. Use `--translation-dir /path/to/translation` to point to a different directory containing those same subdirectories. At startup the TUI checks whether the Python packages can be imported and checks the files for each model. Missing packages disable translation. A missing model disables its own shortcut.

In the open CRD schema, press `F8` for NLLB or `F7` for OPUS. Both use the original descriptions of that CRD and show progress while translating locally. Press `F6` to restore the source text from memory. The schema and CRD JSON show the selected version.

`--beam-size N` sets the search width for both models. It accepts a positive integer and defaults to `4`. For example, `--beam-size 1` uses faster greedy decoding. Larger values generally take more time and memory.

Each model's translation stays in memory until you exit. Press `F7` or `F8` again to show the cached result. If the source descriptions or glossary change, the TUI translates them again.

F7 and F8 read `translation-glossary.json` next to the script. Each entry maps an English term or phrase to its Russian equivalent, such as `"service account": "ServiceAccount"`. Longer matches take priority, so a phrase can supply an inflected form. After editing the glossary, press `F7` or `F8` again from the schema.

## Keyboard Shortcuts

- `j` / `k` or arrow keys: move selection.
- `Enter`: open item or expand/collapse tree node.
- `Space`: expand/collapse tree node.
- Descriptions wrap to the terminal width in the schema tree. Press `d` to read the selected field's full description on a separate screen. Use the arrow keys, `PgUp` / `PgDn`, or `Home` / `End` to scroll. Press `Esc` to return to the selected field.
- In the schema tree, `+` expands the selected branch and all descendants, and `-` collapses them. Both keys work on the numeric keypad. `Home` / `End` jump to the first or last visible node.
- `Tab`, `h`, `l`, left/right arrows: switch tabs.
- `PgUp` / `PgDn`: move by one visible page in the CRD catalog.
- `Home` / `End`: jump to the first or last CRD in the current list.
- `/`: edit a live case-insensitive regex filter over CRD name, kind, and group. The pattern can match anywhere in a field. Press `/` or `Enter` to navigate the filtered list. Erase the pattern to restore all CRDs.
- `r`: refresh current list.
- `b` or `Esc`: go back.
- `c`: switch cluster context.
- `i`: show cluster information.
- `F6` / `F7` / `F8` in the schema: show the original descriptions, translate with OPUS, or translate with NLLB.
- `F9`: launch `k9s` for the current context/resource when available.
- `p`: show k9s plugin YAML.
- `?`: toggle full help.
- `q` or `Ctrl+C`: quit.

Letter shortcuts work with Caps Lock and the corresponding keys in the Russian layout. In the catalog, the Russian layout uses `.` for the filter and `,` for help. While editing the filter, type the regex as written and press `Enter` or `Esc` to navigate the results in either layout.

## k9s Integration

Print a plugin snippet:

```bash
./crd-wizard.py --print-k9s-plugin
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
      - /path/to/crd-wizard.py
      - --kind
      - $COL-KIND
```

## Test Data

Ready-to-load kind test data is available in `test-data/kind/`.

```bash
kind create cluster --name crd-wizard-lab --config test-data/kind/kind-two-node.yaml
test-data/kind/load-test-data.sh kind-crd-wizard-lab
./crd-wizard.py --context kind-crd-wizard-lab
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
