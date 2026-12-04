# Changelog

All notable changes to CRD Wizard Py are documented in this file.

## [1.1.0] - 2026-12-03

- Renamed the Python entry point to `crd-wizard.py`.
- Show CRD loading progress, empty source results, and persistent error details in the catalog.
- Export all cluster CRDs to JSON and browse a JSON file offline.
- Filter the CRD catalog as you type a regular expression. Page Up and Page Down use the visible page size, and Home and End jump to the first and last entries.
- Show schema names, types, and descriptions in separate colors, highlight the selected row, and expand or collapse a whole branch with `+` or `-`.
- Support numeric keypad `+` and `-` in PuTTY and letter shortcuts with Caps Lock or the Russian layout. Use `F9` to launch k9s.
- Show keyboard hints for the current screen or tab, including while editing a filter.

## [1.0.0] - 2026-06-18

### Added

- Initial public release of CRD Wizard Py.
- Single-file Python 3.8+ terminal UI for browsing Kubernetes CRDs and Custom Resources.
- CRD catalog with filtering, refresh, and optional instance counting.
- OpenAPI v3 schema explorer with expandable tree navigation.
- Custom Resource instance browser with resource tree, formatted JSON, and related Events views.
- Multi-cluster workflow through kubeconfig contexts.
- k9s integration with generated plugin snippet and optional in-app launch.
- kind-based test data for local verification.
