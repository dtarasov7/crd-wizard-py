#!/usr/bin/env python3
"""
Single-file Python TUI for exploring Kubernetes CRDs and CRs.

Runtime requirements:
  - Python 3.8+
  - kubectl in PATH, configured for the target clusters

No third-party Python packages are required.
"""

import argparse
import concurrent.futures
import curses
import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


APP_NAME = "CRD Wizard Py"

__VERSION__ = "1.0.0"
__AUTHOR__ = "Tarasov Dmitry"


def _now_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def parse_timestamp(value: str) -> Optional[_dt.datetime]:
    if not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return _dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def human_age(timestamp: Optional[_dt.datetime]) -> str:
    if timestamp is None:
        return "-"
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=_dt.timezone.utc)
    delta = _now_utc() - timestamp
    seconds = max(0, int(delta.total_seconds()))
    units = (
        ("y", 365 * 24 * 3600),
        ("d", 24 * 3600),
        ("h", 3600),
        ("m", 60),
        ("s", 1),
    )
    for suffix, size in units:
        value = seconds // size
        if value:
            return "%d%s" % (value, suffix)
    return "0s"


def shorten(value: Any, width: int) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\n", " ")
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[: width - 3] + "..."


def deep_get(obj: Dict[str, Any], path: Sequence[str], default: Any = None) -> Any:
    cur: Any = obj
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def remove_managed_fields(obj: Dict[str, Any]) -> Dict[str, Any]:
    clone = json.loads(json.dumps(obj))
    metadata = clone.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("managedFields", None)
    return clone


class KubectlError(RuntimeError):
    pass


class Kubectl:
    def __init__(
        self,
        kubeconfig: str = "",
        context: str = "",
        timeout: int = 30,
        debug: bool = False,
    ) -> None:
        self.kubeconfig = kubeconfig
        self.context = context
        self.timeout = timeout
        self.debug = debug

    def clone_for_context(self, context: str) -> "Kubectl":
        return Kubectl(self.kubeconfig, context, self.timeout, self.debug)

    def _base(self) -> List[str]:
        cmd = ["kubectl"]
        if self.kubeconfig:
            cmd.extend(["--kubeconfig", self.kubeconfig])
        if self.context:
            cmd.extend(["--context", self.context])
        return cmd

    def run(self, args: Sequence[str], timeout: Optional[int] = None) -> str:
        if shutil.which("kubectl") is None:
            raise KubectlError("kubectl was not found in PATH")
        cmd = self._base() + list(args)
        if self.debug:
            sys.stderr.write("+ %s\n" % " ".join(cmd))
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout or self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise KubectlError("kubectl timed out: %s" % " ".join(cmd)) from exc
        except OSError as exc:
            raise KubectlError(str(exc)) from exc
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            raise KubectlError(detail or "kubectl exited with %d" % proc.returncode)
        return proc.stdout

    def json(self, args: Sequence[str], timeout: Optional[int] = None) -> Dict[str, Any]:
        out = self.run(list(args) + ["-o", "json"], timeout=timeout)
        try:
            return json.loads(out)
        except json.JSONDecodeError as exc:
            raise KubectlError("kubectl returned invalid JSON") from exc

    def current_context(self) -> str:
        if self.context:
            return self.context
        try:
            return self.run(["config", "current-context"], timeout=10).strip()
        except KubectlError:
            return ""

    def contexts(self) -> List[str]:
        try:
            out = self.run(["config", "get-contexts", "-o", "name"], timeout=10)
            names = [line.strip() for line in out.splitlines() if line.strip()]
        except KubectlError:
            names = []
        current = self.current_context()
        if current and current not in names:
            names.insert(0, current)
        return names

    def server_version(self) -> str:
        try:
            data = self.json(["version"], timeout=15)
            return deep_get(data, ["serverVersion", "gitVersion"], "-")
        except KubectlError as exc:
            return "unavailable: %s" % exc

    def list_crds(self, count_instances: bool = True) -> List[Dict[str, Any]]:
        data = self.json(["get", "crd"], timeout=max(self.timeout, 45))
        crds: List[Dict[str, Any]] = []
        for item in data.get("items", []):
            spec = item.get("spec", {})
            names = spec.get("names", {})
            versions = spec.get("versions", [])
            storage_version = ""
            served_version = ""
            for version in versions:
                if version.get("storage"):
                    storage_version = version.get("name", "")
                if not served_version and version.get("served", True):
                    served_version = version.get("name", "")
            if not storage_version and versions:
                storage_version = versions[0].get("name", "")
            crds.append(
                {
                    "name": item.get("metadata", {}).get("name", ""),
                    "kind": names.get("kind", ""),
                    "plural": names.get("plural", ""),
                    "group": spec.get("group", ""),
                    "scope": spec.get("scope", ""),
                    "version": storage_version or served_version,
                    "versions": [v.get("name", "") for v in versions],
                    "raw": item,
                    "instances": None,
                }
            )
        crds.sort(key=lambda c: (c.get("kind", "").lower(), c.get("name", "")))
        if count_instances and crds:
            self._fill_instance_counts(crds)
        return crds

    def _fill_instance_counts(self, crds: List[Dict[str, Any]]) -> None:
        workers = min(8, max(1, len(crds)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            future_to_crd = {
                pool.submit(self.count_instances, crd): crd for crd in crds
            }
            for future in concurrent.futures.as_completed(future_to_crd):
                crd = future_to_crd[future]
                try:
                    crd["instances"] = future.result()
                except Exception:
                    crd["instances"] = None

    def resource_ref(self, crd: Dict[str, Any]) -> str:
        plural = crd.get("plural") or crd.get("name", "").split(".", 1)[0]
        group = crd.get("group", "")
        return "%s.%s" % (plural, group) if group else plural

    def count_instances(self, crd: Dict[str, Any]) -> Optional[int]:
        args = ["get", self.resource_ref(crd)]
        if crd.get("scope") == "Namespaced":
            args.append("--all-namespaces")
        data = self.json(args, timeout=8)
        return len(data.get("items", []))

    def list_crs(self, crd: Dict[str, Any]) -> List[Dict[str, Any]]:
        args = ["get", self.resource_ref(crd)]
        if crd.get("scope") == "Namespaced":
            args.append("--all-namespaces")
        data = self.json(args, timeout=max(self.timeout, 45))
        items = data.get("items", [])
        items.sort(
            key=lambda obj: (
                obj.get("metadata", {}).get("namespace", ""),
                obj.get("metadata", {}).get("name", ""),
            )
        )
        return items

    def get_cr(self, crd: Dict[str, Any], item: Dict[str, Any]) -> Dict[str, Any]:
        meta = item.get("metadata", {})
        args = ["get", self.resource_ref(crd), meta.get("name", "")]
        namespace = meta.get("namespace", "")
        if namespace:
            args.extend(["-n", namespace])
        return self.json(args, timeout=self.timeout)

    def events_for(self, item: Dict[str, Any]) -> List[Dict[str, Any]]:
        uid = deep_get(item, ["metadata", "uid"], "")
        if not uid:
            return []
        try:
            data = self.json(
                [
                    "get",
                    "events",
                    "--all-namespaces",
                    "--field-selector",
                    "involvedObject.uid=%s" % uid,
                ],
                timeout=15,
            )
            return data.get("items", [])
        except KubectlError:
            return []


class TreeNode:
    def __init__(
        self,
        label: str,
        kind: str = "",
        detail: str = "",
        children: Optional[List["TreeNode"]] = None,
        expanded: bool = False,
    ) -> None:
        self.label = label
        self.kind = kind
        self.detail = detail
        self.children = children or []
        self.expanded = expanded


def schema_for_crd(crd: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    versions = deep_get(crd, ["raw", "spec", "versions"], [])
    selected: Optional[Dict[str, Any]] = None
    for version in versions:
        if version.get("storage"):
            selected = version
            break
    if selected is None:
        for version in versions:
            if version.get("served", True):
                selected = version
                break
    if selected is None and versions:
        selected = versions[0]
    if not selected:
        return "", {}
    schema = deep_get(selected, ["schema", "openAPIV3Schema"], {}) or {}
    return selected.get("name", ""), schema


def build_schema_tree(crd: Dict[str, Any]) -> TreeNode:
    version, schema = schema_for_crd(crd)
    title = "openAPIV3Schema"
    if version:
        title += " (%s)" % version
    return _schema_node(title, schema, expanded=True, required=[])


def _schema_node(
    name: str,
    schema: Dict[str, Any],
    expanded: bool = False,
    required: Optional[Iterable[str]] = None,
) -> TreeNode:
    required_set = set(required or [])
    node_type = schema.get("type") or ("object" if schema.get("properties") else "")
    enum = schema.get("enum")
    detail_parts = []
    if name in required_set:
        detail_parts.append("required")
    if enum:
        detail_parts.append("enum: %s" % ", ".join(shorten(x, 18) for x in enum[:5]))
    if schema.get("format"):
        detail_parts.append("format: %s" % schema.get("format"))
    if schema.get("description"):
        detail_parts.append(schema.get("description", ""))
    node = TreeNode(name, node_type, " | ".join(detail_parts), expanded=expanded)
    props = schema.get("properties")
    if isinstance(props, dict):
        child_required = schema.get("required") or []
        for key in sorted(props):
            node.children.append(
                _schema_node(key, props[key], expanded=False, required=child_required)
            )
    items = schema.get("items")
    if isinstance(items, dict):
        node.children.append(_schema_node("[items]", items, expanded=False))
    additional = schema.get("additionalProperties")
    if isinstance(additional, dict):
        node.children.append(
            _schema_node("[additionalProperties]", additional, expanded=False)
        )
    return node


def build_object_tree(name: str, obj: Any, expanded: bool = True) -> TreeNode:
    if isinstance(obj, dict):
        node = TreeNode(name, "object", "%d keys" % len(obj), expanded=expanded)
        for key in sorted(obj):
            node.children.append(build_object_tree(key, obj[key], expanded=False))
        return node
    if isinstance(obj, list):
        node = TreeNode(name, "array", "%d items" % len(obj), expanded=expanded)
        for idx, value in enumerate(obj[:200]):
            node.children.append(build_object_tree("[%d]" % idx, value, expanded=False))
        if len(obj) > 200:
            node.children.append(TreeNode("[...]", "", "%d more items" % (len(obj) - 200)))
        return node
    return TreeNode(name, type(obj).__name__, repr(obj))


def flatten_tree(root: TreeNode) -> List[Tuple[int, TreeNode]]:
    rows: List[Tuple[int, TreeNode]] = []

    def walk(node: TreeNode, depth: int) -> None:
        rows.append((depth, node))
        if node.expanded:
            for child in node.children:
                walk(child, depth + 1)

    walk(root, 0)
    return rows


def cr_status(item: Dict[str, Any]) -> str:
    status = item.get("status", {})
    if not isinstance(status, dict):
        return "-"
    phase = status.get("phase")
    if phase:
        return str(phase)
    conditions = status.get("conditions")
    if isinstance(conditions, list) and conditions:
        for cond in conditions:
            if not isinstance(cond, dict):
                continue
            if str(cond.get("status", "")).lower() == "false":
                return str(cond.get("reason") or cond.get("type") or "NotReady")
        first = conditions[0]
        if isinstance(first, dict):
            return str(first.get("reason") or first.get("type") or "Unknown")
    ready = status.get("readyReplicas")
    replicas = status.get("replicas")
    if ready is not None or replicas is not None:
        return "%s/%s ready" % (ready or 0, replicas or 0)
    return "Unknown"


def json_pretty(obj: Any) -> List[str]:
    return json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True).splitlines()


def plugin_yaml(script_path: str) -> str:
    return textwrap.dedent(
        """\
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
              - {script}
              - --kind
              - $COL-KIND
        """
    ).format(script=script_path)


class C:
    HEADER = 1
    SELECT = 2
    MUTED = 3
    ERROR = 4
    ACCENT = 5


class Tui:
    def __init__(self, stdscr: "curses._CursesWindow", args: argparse.Namespace) -> None:
        self.stdscr = stdscr
        self.args = args
        self.client = Kubectl(args.kubeconfig, args.context, args.timeout, args.debug)
        self.context = self.client.current_context()
        self.contexts: List[str] = []
        self.view = "crds"
        self.stack: List[str] = []
        self.message = ""
        self.message_until = 0.0
        self.error = ""
        self.loading = False
        self.help_full = False
        self.filter_mode = False
        self.filter_text = ""
        self.crds: List[Dict[str, Any]] = []
        self.filtered_crds: List[Dict[str, Any]] = []
        self.crd_cursor = 0
        self.crd_scroll = 0
        self.selected_crd: Optional[Dict[str, Any]] = None
        self.crd_tabs = ["Schema", "Instances", "CRD JSON"]
        self.crd_tab = 0
        self.schema_root: Optional[TreeNode] = None
        self.schema_cursor = 0
        self.schema_scroll = 0
        self.instances: List[Dict[str, Any]] = []
        self.instances_loaded = False
        self.instance_cursor = 0
        self.instance_scroll = 0
        self.selected_cr: Optional[Dict[str, Any]] = None
        self.cr_tabs = ["Resource Tree", "JSON", "Events"]
        self.cr_tab = 0
        self.cr_tree: Optional[TreeNode] = None
        self.cr_tree_cursor = 0
        self.cr_tree_scroll = 0
        self.json_scroll = 0
        self.events: List[Dict[str, Any]] = []
        self.events_scroll = 0
        self.cluster_cursor = 0
        self.cluster_scroll = 0
        self.info_lines: List[str] = []

    def run(self) -> None:
        curses.curs_set(0)
        self.stdscr.keypad(True)
        self.stdscr.timeout(250)
        self.init_colors()
        self.reload_crds(initial=True)
        self.loop()

    def init_colors(self) -> None:
        if not curses.has_colors():
            return
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(C.HEADER, curses.COLOR_CYAN, -1)
        curses.init_pair(C.SELECT, curses.COLOR_BLACK, curses.COLOR_CYAN)
        curses.init_pair(C.MUTED, curses.COLOR_WHITE, -1)
        curses.init_pair(C.ERROR, curses.COLOR_RED, -1)
        curses.init_pair(C.ACCENT, curses.COLOR_YELLOW, -1)

    def attr(self, color: int, extra: int = 0) -> int:
        if curses.has_colors():
            return curses.color_pair(color) | extra
        return extra

    def loop(self) -> None:
        while True:
            self.draw()
            key = self.stdscr.getch()
            if key == -1:
                continue
            if self.handle_key(key):
                break

    def set_message(self, text: str, seconds: float = 3.0) -> None:
        self.message = text
        self.message_until = time.time() + seconds

    def set_error(self, text: str) -> None:
        self.error = text
        self.set_message(text, seconds=6.0)

    def clear_error_if_expired(self) -> None:
        if self.message and time.time() > self.message_until:
            self.message = ""
            self.error = ""

    def with_loading(self, message: str, func: Any) -> Any:
        self.loading = True
        self.message = message
        self.message_until = time.time() + 3600
        self.draw()
        try:
            return func()
        finally:
            self.loading = False
            self.message = ""

    def reload_crds(self, initial: bool = False) -> None:
        def load() -> List[Dict[str, Any]]:
            self.context = self.client.current_context()
            self.contexts = self.client.contexts()
            return self.client.list_crds(count_instances=not self.args.no_counts)

        try:
            self.crds = self.with_loading("Loading CRDs from cluster...", load)
            self.apply_filter()
            if self.args.crd or self.args.kind:
                self.focus_requested_crd()
            elif initial:
                self.set_message("Loaded %d CRDs" % len(self.crds), seconds=2.0)
        except KubectlError as exc:
            self.crds = []
            self.filtered_crds = []
            self.set_error(str(exc))

    def focus_requested_crd(self) -> None:
        needle_crd = (self.args.crd or "").lower()
        needle_kind = (self.args.kind or "").lower()
        for idx, crd in enumerate(self.filtered_crds):
            if needle_crd and crd.get("name", "").lower() == needle_crd:
                self.crd_cursor = idx
                self.open_selected_crd()
                return
            if needle_kind and crd.get("kind", "").lower() == needle_kind:
                self.crd_cursor = idx
                self.open_selected_crd()
                return
        if needle_crd or needle_kind:
            self.set_message("Requested CRD/Kind was not found", seconds=5.0)

    def apply_filter(self) -> None:
        query = self.filter_text.lower().strip()
        if not query:
            self.filtered_crds = list(self.crds)
        else:
            self.filtered_crds = [
                crd
                for crd in self.crds
                if query in crd.get("name", "").lower()
                or query in crd.get("kind", "").lower()
                or query in crd.get("group", "").lower()
            ]
        self.crd_cursor = min(self.crd_cursor, max(0, len(self.filtered_crds) - 1))
        self.crd_scroll = min(self.crd_scroll, self.crd_cursor)

    def open_selected_crd(self) -> None:
        if not self.filtered_crds:
            return
        self.selected_crd = self.filtered_crds[self.crd_cursor]
        self.schema_root = build_schema_tree(self.selected_crd)
        self.schema_cursor = 0
        self.schema_scroll = 0
        self.crd_tab = 0
        self.instances = []
        self.instances_loaded = False
        self.instance_cursor = 0
        self.instance_scroll = 0
        self.stack.append(self.view)
        self.view = "crd"

    def load_instances(self) -> None:
        if not self.selected_crd:
            return
        try:
            self.instances = self.with_loading(
                "Loading custom resources...",
                lambda: self.client.list_crs(self.selected_crd),
            )
            self.instances_loaded = True
            self.instance_cursor = min(
                self.instance_cursor, max(0, len(self.instances) - 1)
            )
        except KubectlError as exc:
            self.instances = []
            self.instances_loaded = True
            self.set_error(str(exc))

    def open_selected_cr(self) -> None:
        if not self.selected_crd or not self.instances:
            return
        item = self.instances[self.instance_cursor]
        try:
            self.selected_cr = self.with_loading(
                "Loading resource...",
                lambda: self.client.get_cr(self.selected_crd, item),
            )
        except KubectlError:
            self.selected_cr = item
        clean = remove_managed_fields(self.selected_cr)
        meta = clean.get("metadata", {})
        label = "%s/%s" % (clean.get("kind", "Resource"), meta.get("name", ""))
        self.cr_tree = build_object_tree(label, clean, expanded=True)
        for child in self.cr_tree.children:
            if child.label in ("spec", "status"):
                child.expanded = True
        self.events = self.client.events_for(clean)
        self.cr_tab = 0
        self.cr_tree_cursor = 0
        self.cr_tree_scroll = 0
        self.json_scroll = 0
        self.events_scroll = 0
        self.stack.append(self.view)
        self.view = "cr"

    def open_clusters(self) -> None:
        self.contexts = self.client.contexts()
        current = self.client.current_context()
        self.cluster_cursor = 0
        for i, name in enumerate(self.contexts):
            if name == current:
                self.cluster_cursor = i
                break
        self.stack.append(self.view)
        self.view = "clusters"

    def switch_context(self) -> None:
        if not self.contexts:
            return
        context = self.contexts[self.cluster_cursor]
        self.client = self.client.clone_for_context(context)
        self.context = context
        self.stack = []
        self.view = "crds"
        self.selected_crd = None
        self.selected_cr = None
        self.reload_crds()

    def show_info(self) -> None:
        version = self.with_loading("Reading cluster info...", self.client.server_version)
        self.info_lines = [
            "Cluster context: %s" % (self.client.current_context() or "-"),
            "Kubernetes server: %s" % version,
            "CRDs loaded: %d" % len(self.crds),
            "Contexts in kubeconfig: %d" % len(self.contexts),
            "",
            "Transport: kubectl -o json",
        ]
        self.stack.append(self.view)
        self.view = "info"

    def show_k9s_plugin(self) -> None:
        script = os.path.abspath(sys.argv[0])
        self.info_lines = plugin_yaml(script).splitlines()
        self.stack.append(self.view)
        self.view = "plugin"

    def launch_k9s(self) -> None:
        if shutil.which("k9s") is None:
            self.set_message("k9s was not found. Press p to view plugin YAML.", 5.0)
            return
        cmd = ["k9s"]
        context = self.client.current_context()
        if context:
            cmd.extend(["--context", context])
        if self.selected_cr:
            namespace = deep_get(self.selected_cr, ["metadata", "namespace"], "")
            if namespace:
                cmd.extend(["-n", namespace])
            if self.selected_crd:
                cmd.extend(["-c", self.client.resource_ref(self.selected_crd)])
        elif self.selected_crd:
            cmd.extend(["-c", self.client.resource_ref(self.selected_crd)])
        else:
            cmd.extend(["-c", "crds"])
        curses.endwin()
        try:
            subprocess.run(cmd, check=False)
        finally:
            self.stdscr.refresh()
            self.set_message("Returned from k9s", 2.0)

    def back(self) -> None:
        if self.filter_mode:
            self.filter_mode = False
            return
        if self.stack:
            self.view = self.stack.pop()
        elif self.view != "crds":
            self.view = "crds"

    def handle_key(self, key: int) -> bool:
        if key in (ord("q"), 3):
            if self.filter_mode:
                self.filter_mode = False
                return False
            return True
        if self.filter_mode:
            self.handle_filter_key(key)
            return False
        if key in (27, ord("b")):
            self.back()
            return False
        if key == ord("?"):
            self.help_full = not self.help_full
            return False
        if key == ord("K"):
            self.launch_k9s()
            return False
        if key == ord("p"):
            self.show_k9s_plugin()
            return False
        if self.view == "crds":
            self.handle_crds_key(key)
        elif self.view == "crd":
            self.handle_crd_key(key)
        elif self.view == "cr":
            self.handle_cr_key(key)
        elif self.view == "clusters":
            self.handle_clusters_key(key)
        elif self.view in ("info", "plugin"):
            self.handle_text_key(key)
        return False

    def handle_filter_key(self, key: int) -> None:
        if key in (10, 13, 27):
            self.filter_mode = False
            return
        if key in (curses.KEY_BACKSPACE, 127, 8):
            self.filter_text = self.filter_text[:-1]
            self.apply_filter()
            return
        if 32 <= key <= 126:
            self.filter_text += chr(key)
            self.apply_filter()

    def handle_crds_key(self, key: int) -> None:
        if key in (curses.KEY_UP, ord("k")):
            self.crd_cursor = max(0, self.crd_cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.crd_cursor = min(max(0, len(self.filtered_crds) - 1), self.crd_cursor + 1)
        elif key in (curses.KEY_NPAGE,):
            self.crd_cursor = min(max(0, len(self.filtered_crds) - 1), self.crd_cursor + 10)
        elif key in (curses.KEY_PPAGE,):
            self.crd_cursor = max(0, self.crd_cursor - 10)
        elif key in (10, 13):
            self.open_selected_crd()
        elif key == ord("/"):
            self.filter_mode = True
        elif key == ord("r"):
            self.reload_crds()
        elif key == ord("c"):
            self.open_clusters()
        elif key == ord("i"):
            self.show_info()

    def handle_crd_key(self, key: int) -> None:
        if key in (9, curses.KEY_RIGHT, ord("l")):
            self.crd_tab = (self.crd_tab + 1) % len(self.crd_tabs)
            if self.crd_tab == 1 and not self.instances_loaded:
                self.load_instances()
            return
        if key in (curses.KEY_BTAB, curses.KEY_LEFT, ord("h")):
            self.crd_tab = (self.crd_tab - 1) % len(self.crd_tabs)
            if self.crd_tab == 1 and not self.instances_loaded:
                self.load_instances()
            return
        if self.crd_tab == 0:
            self.handle_tree_key(key, "schema")
        elif self.crd_tab == 1:
            self.handle_instances_key(key)
        else:
            self.handle_json_key(key)

    def handle_tree_key(self, key: int, target: str) -> None:
        if target == "schema":
            root = self.schema_root
            cursor_attr = "schema_cursor"
        else:
            root = self.cr_tree
            cursor_attr = "cr_tree_cursor"
        if root is None:
            return
        rows = flatten_tree(root)
        cursor = getattr(self, cursor_attr)
        if key in (curses.KEY_UP, ord("k")):
            cursor = max(0, cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = min(max(0, len(rows) - 1), cursor + 1)
        elif key in (curses.KEY_NPAGE,):
            cursor = min(max(0, len(rows) - 1), cursor + 10)
        elif key in (curses.KEY_PPAGE,):
            cursor = max(0, cursor - 10)
        elif key in (10, 13, ord(" ")):
            if rows:
                node = rows[cursor][1]
                if node.children:
                    node.expanded = not node.expanded
                    rows = flatten_tree(root)
                    cursor = min(cursor, max(0, len(rows) - 1))
        setattr(self, cursor_attr, cursor)

    def handle_instances_key(self, key: int) -> None:
        if key in (curses.KEY_UP, ord("k")):
            self.instance_cursor = max(0, self.instance_cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.instance_cursor = min(max(0, len(self.instances) - 1), self.instance_cursor + 1)
        elif key in (curses.KEY_NPAGE,):
            self.instance_cursor = min(max(0, len(self.instances) - 1), self.instance_cursor + 10)
        elif key in (curses.KEY_PPAGE,):
            self.instance_cursor = max(0, self.instance_cursor - 10)
        elif key in (10, 13):
            self.open_selected_cr()
        elif key == ord("r"):
            self.instances_loaded = False
            self.load_instances()

    def handle_cr_key(self, key: int) -> None:
        if key in (9, curses.KEY_RIGHT, ord("l")):
            self.cr_tab = (self.cr_tab + 1) % len(self.cr_tabs)
            return
        if key in (curses.KEY_BTAB, curses.KEY_LEFT, ord("h")):
            self.cr_tab = (self.cr_tab - 1) % len(self.cr_tabs)
            return
        if self.cr_tab == 0:
            self.handle_tree_key(key, "cr")
        elif self.cr_tab == 1:
            self.handle_json_key(key)
        else:
            self.handle_events_key(key)

    def handle_json_key(self, key: int) -> None:
        if key in (curses.KEY_UP, ord("k")):
            self.json_scroll = max(0, self.json_scroll - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.json_scroll += 1
        elif key == curses.KEY_NPAGE:
            self.json_scroll += 10
        elif key == curses.KEY_PPAGE:
            self.json_scroll = max(0, self.json_scroll - 10)

    def handle_events_key(self, key: int) -> None:
        if key in (curses.KEY_UP, ord("k")):
            self.events_scroll = max(0, self.events_scroll - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.events_scroll += 1
        elif key == curses.KEY_NPAGE:
            self.events_scroll += 10
        elif key == curses.KEY_PPAGE:
            self.events_scroll = max(0, self.events_scroll - 10)

    def handle_clusters_key(self, key: int) -> None:
        if key in (curses.KEY_UP, ord("k")):
            self.cluster_cursor = max(0, self.cluster_cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.cluster_cursor = min(max(0, len(self.contexts) - 1), self.cluster_cursor + 1)
        elif key in (10, 13):
            self.switch_context()

    def handle_text_key(self, key: int) -> None:
        if key in (curses.KEY_UP, ord("k")):
            self.events_scroll = max(0, self.events_scroll - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.events_scroll += 1

    def draw(self) -> None:
        self.clear_error_if_expired()
        self.stdscr.erase()
        height, width = self.stdscr.getmaxyx()
        self.draw_header(width)
        if self.view == "crds":
            self.draw_crds(height, width)
        elif self.view == "crd":
            self.draw_crd(height, width)
        elif self.view == "cr":
            self.draw_cr(height, width)
        elif self.view == "clusters":
            self.draw_clusters(height, width)
        elif self.view in ("info", "plugin"):
            self.draw_text_page(height, width)
        self.draw_footer(height, width)
        self.stdscr.refresh()

    def safe_add(self, y: int, x: int, text: str, attr: int = 0) -> None:
        height, width = self.stdscr.getmaxyx()
        if y < 0 or y >= height or x >= width:
            return
        try:
            self.stdscr.addnstr(y, max(0, x), text, max(0, width - max(0, x) - 1), attr)
        except curses.error:
            return

    def draw_header(self, width: int) -> None:
        title = "%s %s" % (APP_NAME, __VERSION__)
        context = self.client.current_context() or "-"
        right = "context: %s" % context
        self.safe_add(0, 1, title, self.attr(C.HEADER, curses.A_BOLD))
        self.safe_add(0, max(1, width - len(right) - 2), right, self.attr(C.MUTED))
        self.safe_add(1, 0, "-" * max(0, width - 1), self.attr(C.MUTED))

    def draw_footer(self, height: int, width: int) -> None:
        if height < 3:
            return
        if self.loading:
            text = self.message or "Loading..."
            attr = self.attr(C.ACCENT)
        elif self.filter_mode:
            text = "/%s" % self.filter_text
            attr = self.attr(C.ACCENT)
        elif self.message:
            text = self.message
            attr = self.attr(C.ERROR if self.error else C.ACCENT)
        elif self.help_full:
            text = (
                "j/k move | enter open/expand | tab switch | b/esc back | / filter | "
                "r refresh | c clusters | i info | K k9s | p plugin | q quit"
            )
            attr = self.attr(C.MUTED)
        else:
            text = "? help | enter open | tab switch | b back | q quit"
            attr = self.attr(C.MUTED)
        self.safe_add(height - 2, 0, "-" * max(0, width - 1), self.attr(C.MUTED))
        self.safe_add(height - 1, 1, shorten(text, width - 2), attr)

    def draw_crds(self, height: int, width: int) -> None:
        title = "CRD catalog"
        if self.filter_text:
            title += " filter=%r" % self.filter_text
        self.safe_add(2, 1, title, self.attr(C.HEADER, curses.A_BOLD))
        rows = []
        for crd in self.filtered_crds:
            count = crd.get("instances")
            count_text = "?" if count is None else str(count)
            rows.append(
                [
                    crd.get("kind", ""),
                    crd.get("name", ""),
                    crd.get("scope", ""),
                    crd.get("version", ""),
                    count_text,
                ]
            )
        self.crd_scroll = self.draw_table(
            4,
            height - 3,
            width,
            ["KIND", "FULL NAME", "SCOPE", "VERSION", "CRS"],
            rows,
            self.crd_cursor,
            self.crd_scroll,
            [0.24, 0.43, 0.12, 0.12, 0.09],
        )
        if not rows:
            self.safe_add(5, 3, "No CRDs found.", self.attr(C.MUTED))

    def draw_crd(self, height: int, width: int) -> None:
        if not self.selected_crd:
            return
        title = "%s (%s)" % (
            self.selected_crd.get("name", ""),
            self.selected_crd.get("kind", ""),
        )
        self.safe_add(2, 1, shorten(title, width - 2), self.attr(C.HEADER, curses.A_BOLD))
        self.draw_tabs(3, 1, self.crd_tabs, self.crd_tab)
        if self.crd_tab == 0:
            if self.schema_root:
                self.schema_scroll = self.draw_tree(
                    5,
                    height - 3,
                    width,
                    self.schema_root,
                    self.schema_cursor,
                    self.schema_scroll,
                )
        elif self.crd_tab == 1:
            if self.instances_loaded and not self.instances:
                self.safe_add(5, 3, "No custom resources found for this CRD.", self.attr(C.MUTED))
            elif not self.instances_loaded:
                self.safe_add(5, 3, "Press r to load instances.", self.attr(C.MUTED))
            rows = []
            for item in self.instances:
                meta = item.get("metadata", {})
                ts = parse_timestamp(meta.get("creationTimestamp", ""))
                rows.append(
                    [
                        meta.get("name", ""),
                        meta.get("namespace", ""),
                        cr_status(item),
                        human_age(ts),
                    ]
                )
            self.instance_scroll = self.draw_table(
                5,
                height - 3,
                width,
                ["NAME", "NAMESPACE", "STATUS", "AGE"],
                rows,
                self.instance_cursor,
                self.instance_scroll,
                [0.42, 0.25, 0.23, 0.10],
            )
        else:
            lines = json_pretty(self.selected_crd.get("raw", {}))
            self.json_scroll = self.draw_lines(5, height - 3, width, lines, self.json_scroll)

    def draw_cr(self, height: int, width: int) -> None:
        if not self.selected_cr:
            return
        meta = self.selected_cr.get("metadata", {})
        title = "%s/%s" % (self.selected_cr.get("kind", "Resource"), meta.get("name", ""))
        if meta.get("namespace"):
            title += " ns=%s" % meta.get("namespace")
        self.safe_add(2, 1, shorten(title, width - 2), self.attr(C.HEADER, curses.A_BOLD))
        self.draw_tabs(3, 1, self.cr_tabs, self.cr_tab)
        if self.cr_tab == 0 and self.cr_tree:
            self.cr_tree_scroll = self.draw_tree(
                5, height - 3, width, self.cr_tree, self.cr_tree_cursor, self.cr_tree_scroll
            )
        elif self.cr_tab == 1:
            lines = json_pretty(remove_managed_fields(self.selected_cr))
            max_scroll = max(0, len(lines) - max(1, height - 8))
            self.json_scroll = min(self.json_scroll, max_scroll)
            self.json_scroll = self.draw_lines(5, height - 3, width, lines, self.json_scroll)
        else:
            lines = self.event_lines()
            self.events_scroll = self.draw_lines(5, height - 3, width, lines, self.events_scroll)

    def draw_clusters(self, height: int, width: int) -> None:
        self.safe_add(2, 1, "Cluster contexts", self.attr(C.HEADER, curses.A_BOLD))
        rows = []
        current = self.client.current_context()
        for context in self.contexts:
            rows.append([context, "current" if context == current else ""])
        self.cluster_scroll = self.draw_table(
            4,
            height - 3,
            width,
            ["CONTEXT", ""],
            rows,
            self.cluster_cursor,
            self.cluster_scroll,
            [0.82, 0.18],
        )
        if not rows:
            self.safe_add(5, 3, "No kubeconfig contexts found.", self.attr(C.MUTED))

    def draw_text_page(self, height: int, width: int) -> None:
        title = "k9s plugin YAML" if self.view == "plugin" else "Cluster information"
        self.safe_add(2, 1, title, self.attr(C.HEADER, curses.A_BOLD))
        self.events_scroll = self.draw_lines(
            4, height - 3, width, self.info_lines, self.events_scroll
        )

    def draw_tabs(self, y: int, x: int, tabs: Sequence[str], active: int) -> None:
        col = x
        for i, tab in enumerate(tabs):
            text = " %s " % tab
            attr = self.attr(C.SELECT if i == active else C.MUTED, curses.A_BOLD if i == active else 0)
            self.safe_add(y, col, text, attr)
            col += len(text) + 1

    def draw_table(
        self,
        top: int,
        bottom: int,
        width: int,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        cursor: int,
        scroll: int,
        ratios: Sequence[float],
    ) -> int:
        available = max(20, width - 4)
        col_widths = [max(4, int(available * ratio)) for ratio in ratios]
        diff = available - sum(col_widths) - len(col_widths) + 1
        if col_widths:
            col_widths[-1] = max(4, col_widths[-1] + diff)
        header = " ".join(shorten(h, col_widths[i]).ljust(col_widths[i]) for i, h in enumerate(headers))
        self.safe_add(top, 1, header, self.attr(C.HEADER, curses.A_BOLD))
        visible = max(1, bottom - top - 1)
        scroll = self.adjust_scroll(cursor, scroll, visible, len(rows))
        for offset, row in enumerate(rows[scroll : scroll + visible]):
            idx = scroll + offset
            y = top + 1 + offset
            text = " ".join(
                shorten(row[i] if i < len(row) else "", col_widths[i]).ljust(col_widths[i])
                for i in range(len(headers))
            )
            attr = self.attr(C.SELECT) if idx == cursor else 0
            self.safe_add(y, 1, text, attr)
        return scroll

    def draw_tree(
        self,
        top: int,
        bottom: int,
        width: int,
        root: TreeNode,
        cursor: int,
        scroll: int,
    ) -> int:
        rows = flatten_tree(root)
        visible = max(1, bottom - top)
        scroll = self.adjust_scroll(cursor, scroll, visible, len(rows))
        for offset, (depth, node) in enumerate(rows[scroll : scroll + visible]):
            idx = scroll + offset
            y = top + offset
            icon = "+"
            if node.children and node.expanded:
                icon = "-"
            elif not node.children:
                icon = " "
            prefix = "  " * depth + icon + " "
            detail = node.detail
            type_text = " <%s>" % node.kind if node.kind else ""
            line = prefix + node.label + type_text
            if detail:
                line += "  " + detail
            attr = self.attr(C.SELECT) if idx == cursor else 0
            self.safe_add(y, 1, shorten(line, width - 2), attr)
        return scroll

    def draw_lines(
        self,
        top: int,
        bottom: int,
        width: int,
        lines: Sequence[str],
        scroll: int,
    ) -> int:
        visible = max(1, bottom - top)
        max_scroll = max(0, len(lines) - visible)
        scroll = min(max(0, scroll), max_scroll)
        for offset, line in enumerate(lines[scroll : scroll + visible]):
            self.safe_add(top + offset, 1, shorten(line, width - 2))
        if not lines:
            self.safe_add(top, 1, "No data.", self.attr(C.MUTED))
        return scroll

    def adjust_scroll(self, cursor: int, scroll: int, visible: int, total: int) -> int:
        if total <= 0:
            return 0
        cursor = min(max(0, cursor), total - 1)
        if cursor < scroll:
            scroll = cursor
        elif cursor >= scroll + visible:
            scroll = cursor - visible + 1
        return min(max(0, scroll), max(0, total - visible))

    def event_lines(self) -> List[str]:
        if not self.events:
            return ["No events found for this resource."]
        lines = []
        for event in self.events:
            ts = parse_timestamp(
                event.get("lastTimestamp")
                or event.get("eventTime")
                or event.get("firstTimestamp")
                or deep_get(event, ["metadata", "creationTimestamp"], "")
            )
            lines.append(
                "%-6s %-8s %-24s %s"
                % (
                    human_age(ts),
                    event.get("type", ""),
                    event.get("reason", ""),
                    event.get("message", ""),
                )
            )
        return lines


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Explore Kubernetes CRDs and CRs in a single-file Python TUI."
    )
    parser.add_argument("--kubeconfig", default="", help="Path to kubeconfig")
    parser.add_argument("--context", default="", help="Kubeconfig context")
    parser.add_argument("--crd", default="", help="Focus CRD by full name")
    parser.add_argument("--kind", default="", help="Focus CRD by Kind (useful from k9s)")
    parser.add_argument(
        "--no-counts",
        action="store_true",
        help="Do not count CR instances in the catalog",
    )
    parser.add_argument("--timeout", type=int, default=30, help="kubectl timeout in seconds")
    parser.add_argument("--debug", action="store_true", help="Print kubectl commands to stderr")
    parser.add_argument(
        "--print-k9s-plugin",
        action="store_true",
        help="Print a k9s plugin snippet for this script and exit",
    )
    parser.add_argument("--version", action="version", version="%s %s" % (APP_NAME, __VERSION__))
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.print_k9s_plugin:
        print(plugin_yaml(os.path.abspath(sys.argv[0])), end="")
        return 0
    try:
        curses.wrapper(lambda stdscr: Tui(stdscr, args).run())
    except KeyboardInterrupt:
        return 130
    except KubectlError as exc:
        sys.stderr.write("kubectl error: %s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
