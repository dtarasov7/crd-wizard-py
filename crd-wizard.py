#!/usr/bin/env python3
"""
Single-file Python TUI for exploring Kubernetes CRDs and CRs.

Runtime requirements:
  - Python 3.8+
  - kubectl in PATH for cluster access

Offline translation optionally uses CTranslate2 and SentencePiece.
"""

import argparse
import concurrent.futures
import copy
import curses
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union


APP_NAME = "CRD Wizard Py"
RUSSIAN_KEYS = str.maketrans(
    "йцукенгшщзхъфывапролджэячсмитьбю.,",
    "qwertyuiop[]asdfghjkl;'zxcvbnm,./?",
)

__VERSION__ = "1.1.0"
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
        crds = crd_catalog(data.get("items", []))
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


def crd_catalog(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    crds: List[Dict[str, Any]] = []
    for item in items:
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
    return crds


def load_crd_file(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
    items = deep_get(data, ["items"])
    if not isinstance(items, list):
        raise ValueError("expected a JSON object with a CRD items array")
    for index, item in enumerate(items, 1):
        if (
            deep_get(item, ["kind"]) != "CustomResourceDefinition"
            or not isinstance(deep_get(item, ["metadata", "name"]), str)
            or not isinstance(deep_get(item, ["spec", "names", "kind"]), str)
        ):
            raise ValueError("invalid CRD at item %d" % index)
    try:
        return crd_catalog(items)
    except (AttributeError, TypeError) as exc:
        raise ValueError("invalid CRD spec: %s" % exc) from exc


def export_crds(client: Kubectl, path: str) -> int:
    data = client.json(["get", "crd"], timeout=max(client.timeout, 45))
    # Publish only a complete file and preserve any existing destination.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=os.path.dirname(path) or "."
    ) as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")
        file.flush()
        os.link(file.name, path)
    return len(data.get("items", []))


def schema_descriptions(schema: Any) -> Iterable[Dict[str, Any]]:
    if not isinstance(schema, dict):
        return
    if isinstance(schema.get("description"), str):
        yield schema
    for key in ("properties", "patternProperties", "definitions", "$defs", "dependentSchemas"):
        children = schema.get(key)
        if isinstance(children, dict):
            for child in children.values():
                yield from schema_descriptions(child)
    for key in (
        "items", "additionalItems", "additionalProperties", "not",
        "allOf", "anyOf", "oneOf", "prefixItems", "if", "then", "else", "contains", "propertyNames",
    ):
        children = schema.get(key)
        if isinstance(children, list):
            for child in children:
                yield from schema_descriptions(child)
        else:
            yield from schema_descriptions(children)


def crd_descriptions(raw: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    for version in deep_get(raw, ["spec", "versions"], []):
        yield from schema_descriptions(deep_get(version, ["schema", "openAPIV3Schema"]))
        for column in version.get("additionalPrinterColumns", []):
            if isinstance(column.get("description"), str):
                yield column


# Keep code, links, technical identifiers, and line breaks verbatim.
TRANSLATION_MODELS = {
    "NLLB": ("nllb-600m-ct2", ("sentencepiece.bpe.model",)),
    "OPUS": ("opus-en-ru-ct2", ("source.spm", "target.spm")),
}


def translation_availability(directory: Path) -> Dict[str, str]:
    packages = directory / ".translation-libs"
    if packages.is_dir() and str(packages) not in sys.path:
        sys.path.insert(0, str(packages))
    try:
        import ctranslate2
        import sentencepiece
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        return {name: "Translation packages unavailable: %s" % exc for name in TRANSLATION_MODELS}

    unavailable = {}
    for name, (folder, tokenizers) in TRANSLATION_MODELS.items():
        model = directory / folder
        required = ("config.json", "model.bin") + tokenizers
        missing = [filename for filename in required if not (model / filename).is_file()]
        if not (model / "shared_vocabulary.json").is_file() and not all(
            (model / filename).is_file() for filename in ("source_vocabulary.json", "target_vocabulary.json")
        ):
            missing.append("vocabulary")
        if missing:
            unavailable[name] = "%s unavailable: missing %s in %s" % (name, ", ".join(missing), model)
    return unavailable


DESCRIPTION_LITERAL = re.compile(
    r"(```[\s\S]*?```|`+[^`\n]+`+|(?:https?://|oci://|s3://)[^\s<>()\]`]+|"
    r"\]\([^\n)]*\)|\[|\n+|"
    r"(?<![\w/])(?:--[\w-]+|[\w-]+\.[\w.-]*[A-Za-z][\w.-]*|"
    r"[a-z][a-z0-9]*[A-Z][A-Za-z0-9]*|[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*|[A-Z][A-Z0-9_]+)(?!\w))"
)


def translate_descriptions(
    descriptions: Iterable[str], progress: Callable[[str], None], model_name: str, directory: Path,
    beam_size: int,
) -> Dict[str, str]:
    plans: Dict[str, List[str]] = {}
    segments: Dict[str, str] = {}
    for description in dict.fromkeys(descriptions):
        parts = DESCRIPTION_LITERAL.split(description)
        for index in range(0, len(parts), 2):
            text = parts[index].strip()
            if re.search(r"[A-Za-z]{2}", text) and not re.search(r"[А-Яа-яЁё]", text):
                segments[text] = text
        plans[description] = parts
    if not segments:
        return {}

    project_dir = Path(__file__).resolve().parent
    glossary_path = project_dir / "translation-glossary.json"
    glossary = {}
    if glossary_path.is_file():
        with glossary_path.open(encoding="utf-8") as file:
            entries = json.load(file)
        if not isinstance(entries, dict) or not all(
            isinstance(value, str) and key.strip() and value.strip() for key, value in entries.items()
        ):
            raise ValueError("Expected English to Russian string pairs in translation-glossary.json")
        glossary = {key.lower(): value for key, value in entries.items()}
    terms = sorted(glossary, key=len, reverse=True)
    term_pattern = re.compile(
        r"(?<![\w/-])(?:" + "|".join(map(re.escape, terms)) + r")(?![\w/-])", re.IGNORECASE
    ) if terms else None
    import ctranslate2
    import sentencepiece

    use_nllb = model_name == "NLLB"
    model = directory / TRANSLATION_MODELS[model_name][0]
    if not model.is_dir():
        raise RuntimeError("Model folder not found: %s" % model)
    progress("Loading %s translation model..." % model_name)
    if use_nllb:
        source = target = sentencepiece.SentencePieceProcessor(model_file=str(model / "sentencepiece.bpe.model"))
    else:
        source = sentencepiece.SentencePieceProcessor(model_file=str(model / "source.spm"))
        target = sentencepiece.SentencePieceProcessor(model_file=str(model / "target.spm"))
    translator = ctranslate2.Translator(str(model), device="cpu", compute_type="int8")

    def translate_batch(inputs: List[str]) -> List[str]:
        tokens = [source.encode(text, out_type=str) + ["</s>"] for text in inputs]
        if use_nllb:
            tokens = [["eng_Latn"] + pieces for pieces in tokens]
        results = translator.translate_batch(
            tokens,
            target_prefix=[["rus_Cyrl"] for _ in inputs] if use_nllb else None,
            beam_size=beam_size,
            max_batch_size=512,
            batch_type="tokens",
        )
        return [target.decode(result.hypotheses[0][int(use_nllb):]) for result in results]

    # Split long prose before encoding to avoid truncating long descriptions.
    jobs = {}
    for text in segments:
        chunks = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)
        pieces = []
        for chunk in chunks:
            words = chunk.split()
            pieces.extend(" ".join(words[i:i + 80]) for i in range(0, len(words), 80))
        jobs[text] = pieces
    pieces_to_translate = sorted(
        {piece for pieces in jobs.values() for piece in pieces}, key=len
    )
    translated = {}
    total = len(pieces_to_translate)
    for start in range(0, total, 24):
        progress("Translating CRD descriptions... %d/%d (%d%%)" % (start, total, 100 * start // total))
        batch = pieces_to_translate[start:start + 24]
        # Numbered markers let the model translate the surrounding sentence as a whole.
        inputs = []
        replacements = []
        for piece in batch:
            matches = list(term_pattern.finditer(piece)) if term_pattern else []
            masked = piece
            markers = []
            number = 900001
            for match in reversed(matches):
                while str(number) in piece:
                    number += 1
                marker = str(number)
                markers.append((marker, glossary[match[0].lower()]))
                masked = masked[:match.start()] + marker + masked[match.end():]
                number += 1
            inputs.append(masked)
            replacements.append(markers)
        for piece, masked, markers, rendered in zip(batch, inputs, replacements, translate_batch(inputs)):
            if markers and not re.search(r"[A-Za-z]", re.sub(r"\b(the|an?)\b", "", masked, flags=re.I)):
                rendered = re.sub(r"\b(the|an?)\s+", "", masked, flags=re.I)
                for marker, value in markers:
                    if value.startswith("если "):
                        rendered = re.sub(r"(?<=\d)\s+(?=" + marker + r"\b)", ", ", rendered)
            elif markers and (any(rendered.count(marker) != 1 for marker, _ in markers)
                              or not re.search(r"[А-Яа-яЁё]", rendered)):
                # If the model drops a marker, translate only the intervening prose.
                fragments = re.split("(" + "|".join(marker for marker, _ in markers) + ")", masked)
                indexes = [i for i in range(0, len(fragments), 2) if re.search(r"[A-Za-z]", fragments[i])]
                if indexes:
                    retry = translate_batch([fragments[i].strip() for i in indexes])
                    for i, item in zip(indexes, retry):
                        fragment = fragments[i]
                        fragments[i] = fragment.replace(fragment.strip(), item)
                rendered = "".join(fragments)
            if markers:
                # Substitute once so digits inside a glossary value are never reprocessed.
                values = dict(markers)
                rendered = re.sub("|".join(values), lambda m: values[m[0]], rendered)
            translated[piece] = rendered if markers or re.search(r"[А-Яа-яЁё]", rendered) else piece
    progress("Translating CRD descriptions... %d/%d (100%%)" % (total, total))
    for text, pieces in jobs.items():
        segments[text] = " ".join(translated[piece] for piece in pieces)
    for description, parts in plans.items():
        for index in range(0, len(parts), 2):
            part = parts[index]
            translated_part = segments.get(part.strip())
            if translated_part is not None:
                parts[index] = part[:len(part) - len(part.lstrip())] + translated_part + part[len(part.rstrip()):]
    output = {}
    for description, parts in plans.items():
        rendered = "".join(parts)
        if rendered != description:
            if description[:1].isupper() and re.match(r"[а-яё]", rendered):
                rendered = rendered[0].upper() + rendered[1:]
            output[description] = rendered
    return output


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
    SCHEMA_SELECTED_TEXT = 6
    SCHEMA_SELECTED_NAME = 7
    SCHEMA_SELECTED_TYPE = 8


class Tui:
    CRD_TABLE_TOP = 4
    CRD_TABLE_BOTTOM_MARGIN = 3

    def __init__(self, stdscr: "curses._CursesWindow", args: argparse.Namespace) -> None:
        self.stdscr = stdscr
        self.args = args
        self.client = Kubectl(args.kubeconfig, args.context, args.timeout, args.debug)
        self.context = args.context
        self.crd_load_error = ""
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
        self.filter_error = ""
        self.crds: List[Dict[str, Any]] = []
        self.translation_dir = args.translation_dir.expanduser().resolve()
        self.translation_errors: Dict[str, str] = {}
        self.translation_cache: Dict[Tuple[str, str, Tuple[str, ...], Optional[int]], Dict[str, str]] = {}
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
        self.description_node: Optional[TreeNode] = None
        self.description_scroll = 0

    def run(self) -> None:
        curses.curs_set(0)
        self.stdscr.keypad(True)
        self.stdscr.timeout(250)
        self.init_colors()
        self.use_numeric_keypad()
        self.translation_errors = translation_availability(self.translation_dir)
        self.reload_crds()
        if self.translation_errors and not self.error:
            disabled = ", ".join(self.translation_errors)
            self.set_message("Translation unavailable: %s. Press F7/F8 in the schema for details." % disabled, 6.0)
        self.loop()

    def use_numeric_keypad(self) -> None:
        # Keep curses decoding cursor keys, but leave the keypad in numeric mode.
        if b"\x1b=" in (curses.tigetstr("smkx") or b""):
            sys.stdout.write("\x1b>")
            sys.stdout.flush()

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
        curses.init_pair(C.SCHEMA_SELECTED_TEXT, curses.COLOR_WHITE, curses.COLOR_BLUE)
        curses.init_pair(C.SCHEMA_SELECTED_NAME, curses.COLOR_YELLOW, curses.COLOR_BLUE)
        curses.init_pair(C.SCHEMA_SELECTED_TYPE, curses.COLOR_CYAN, curses.COLOR_BLUE)

    def attr(self, color: int, extra: int = 0) -> int:
        if curses.has_colors():
            return curses.color_pair(color) | extra
        return extra

    def loop(self) -> None:
        while True:
            self.draw()
            key = self.read_input()
            if key == "\x1b":
                key = self.read_escape_key()
            elif isinstance(key, int) and key >= curses.KEY_MIN:
                # ncurses may decode these using extended terminfo capabilities.
                name = curses.keyname(key)
                if name == b"kpCMA" and self.view == "crd" and self.crd_tab == 0:
                    key = ord("+")  # PuTTY's DEC keypad mode uses the VT220 comma key.
                else:
                    key = {b"kpADD": ord("+"), b"kpSUB": ord("-")}.get(name, key)
            if key == -1:
                continue
            if self.handle_key(key):
                break

    def read_input(self) -> Union[int, str]:
        try:
            return self.stdscr.get_wch()
        except curses.error:
            return -1

    def read_escape_key(self) -> int:
        # Some terminals send navigation or keypad sequences that their terminfo lacks.
        self.stdscr.timeout(100)
        try:
            prefix = self.read_input()
            if prefix not in ("[", "O"):
                if isinstance(prefix, str):
                    curses.unget_wch(prefix)
                elif prefix != -1:
                    curses.ungetch(prefix)
                return 27
            sequence = prefix
            for _ in range(16):
                key = self.read_input()
                if not isinstance(key, str) or not " " <= key <= "~":
                    break
                sequence += key
                if "@" <= key <= "~":
                    break
            if sequence in ("[H", "OH", "[1~", "[7~"):
                return curses.KEY_HOME
            if sequence in ("[F", "OF", "[4~", "[8~"):
                return curses.KEY_END
            function_key = {"[17~": curses.KEY_F6, "[18~": curses.KEY_F7, "[19~": curses.KEY_F8}.get(sequence)
            if function_key is not None:
                return function_key
            if sequence == "Ok" or re.fullmatch(r"\[57413(?:;[0-9]+)?u", sequence):
                return ord("+")
            if sequence == "Ol" and self.view == "crd" and self.crd_tab == 0:
                return ord("+")  # PuTTY in DEC keypad mode.
            if sequence == "Om" or re.fullmatch(r"\[57412(?:;[0-9]+)?u", sequence):
                return ord("-")
            return -1
        finally:
            self.stdscr.timeout(250)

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
        self.error = ""
        self.message = message
        self.message_until = time.time() + 3600
        self.draw()
        try:
            return func()
        finally:
            self.loading = False
            self.message = ""

    def reload_crds(self) -> None:
        path = self.args.crds_file

        def load() -> List[Dict[str, Any]]:
            if path:
                return load_crd_file(path)
            self.context = self.client.current_context()
            self.contexts = self.client.contexts()
            return self.client.list_crds(count_instances=not self.args.no_counts)

        self.crd_load_error = ""
        source = "file %s" % path if path else "cluster"
        try:
            self.crds = self.with_loading("Loading CRDs from %s..." % source, load)
        except (KubectlError, OSError, ValueError) as exc:
            self.crds = []
            self.crd_load_error = str(exc)
            self.set_error("Could not load CRDs from %s: %s" % (source, exc))
        self.apply_filter()
        if self.crds:
            self.set_message("Loaded %d CRDs" % len(self.crds), seconds=2.0)
            if self.args.crd or self.args.kind:
                self.focus_requested_crd()

    def translate_selected_crd(self, model_name: str) -> None:
        if model_name in self.translation_errors:
            self.set_error(self.translation_errors[model_name])
            return
        crd = self.selected_crd
        if crd is None:
            return
        original = crd.get("original_raw", crd["raw"])
        translated_raw = copy.deepcopy(original)
        fields = list(crd_descriptions(translated_raw))
        descriptions = tuple(dict.fromkeys(field["description"] for field in fields))

        def progress(message: str) -> None:
            self.set_message(message, seconds=3600)
            self.draw()

        def translate() -> Dict[str, str]:
            return translate_descriptions(
                descriptions, progress, model_name, self.translation_dir, self.args.beam_size
            )

        try:
            glossary = Path(__file__).resolve().with_name("translation-glossary.json")
            try:
                glossary_revision = glossary.stat().st_mtime_ns
            except FileNotFoundError:
                glossary_revision = None
            cache_key = (crd["name"], model_name, descriptions, glossary_revision)
            cached = cache_key in self.translation_cache
            if not cached:
                self.translation_cache[cache_key] = self.with_loading(
                    "Preparing CRD descriptions for translation...", translate
                )
            translations = self.translation_cache[cache_key]
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            self.set_error("Translation failed: %s" % exc)
            return
        if not translations:
            self.set_message("No English CRD descriptions to translate.")
            return

        updated = 0
        for field in fields:
            translated = translations.get(field["description"])
            if translated is not None:
                field["description"] = translated
                updated += 1
        crd["original_raw"] = original
        crd["raw"] = translated_raw
        self.refresh_schema_descriptions()
        if cached:
            self.set_message("Showing cached %s translation." % model_name)
        else:
            self.set_message("%s translated %d descriptions for this CRD." % (model_name, updated), seconds=5.0)

    def restore_selected_crd(self) -> None:
        crd = self.selected_crd
        if crd is not None and "original_raw" in crd:
            crd["raw"] = crd["original_raw"]
            self.refresh_schema_descriptions()
        self.set_message("Showing original CRD descriptions.")

    def refresh_schema_descriptions(self) -> None:
        if self.selected_crd is not None and self.schema_root is not None:
            pending = [(self.schema_root, build_schema_tree(self.selected_crd))]
            while pending:
                existing, refreshed = pending.pop()
                existing.detail = refreshed.detail
                pending.extend(zip(existing.children, refreshed.children))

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
        self.filter_error = ""
        try:
            pattern = re.compile(self.filter_text, re.IGNORECASE)
        except re.error as exc:
            self.filter_error = str(exc)
            self.filtered_crds = []
        else:
            self.filtered_crds = [
                crd
                for crd in self.crds
                if any(pattern.search(crd.get(field, "")) for field in ("name", "kind", "group"))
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
        if not self.selected_crd or self.args.crds_file:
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
            self.use_numeric_keypad()
            self.set_message("Returned from k9s", 2.0)

    def back(self) -> None:
        if self.filter_mode:
            self.filter_mode = False
            return
        if self.stack:
            self.view = self.stack.pop()
        elif self.view != "crds":
            self.view = "crds"

    def handle_key(self, key: Union[int, str]) -> bool:
        if isinstance(key, str):
            if self.filter_mode and key.isprintable() and key != "/":
                self.filter_text += key
                self.apply_filter()
                return False
            if key.isalpha() or key in (".", ","):
                key = key.lower().translate(RUSSIAN_KEYS)
                if not key.isascii():
                    return False
            key = ord(key)
        if key == 3:
            return True
        if self.filter_mode:
            self.handle_filter_key(key)
            return False
        if key == ord("q"):
            return True
        if key in (27, ord("b")):
            self.back()
            return False
        if key == ord("?"):
            self.help_full = not self.help_full
            return False
        if self.view == "crd" and self.crd_tab == 0:
            if key == curses.KEY_F6:
                self.restore_selected_crd()
                return False
            if key in (curses.KEY_F7, curses.KEY_F8):
                self.translate_selected_crd("OPUS" if key == curses.KEY_F7 else "NLLB")
                return False
        if key == curses.KEY_F9:
            if self.args.crds_file:
                self.set_message("k9s is unavailable in file mode.")
            else:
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
        elif self.view == "description":
            self.handle_description_key(key)
        return False

    def handle_filter_key(self, key: int) -> None:
        if key in (10, 13, 27, ord("/")):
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
        last = max(0, len(self.filtered_crds) - 1)
        if key in (curses.KEY_UP, ord("k")):
            self.crd_cursor = max(0, self.crd_cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.crd_cursor = min(last, self.crd_cursor + 1)
        elif key in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            height, _ = self.stdscr.getmaxyx()
            page = max(1, height - self.CRD_TABLE_BOTTOM_MARGIN - self.CRD_TABLE_TOP - 1)
            step = page if key == curses.KEY_NPAGE else -page
            self.crd_cursor = max(0, min(last, self.crd_cursor + step))
        elif key == curses.KEY_HOME:
            self.crd_cursor = 0
        elif key == curses.KEY_END:
            self.crd_cursor = last
        elif key in (10, 13):
            self.open_selected_crd()
        elif key == ord("/"):
            self.filter_mode = True
        elif key == ord("r"):
            self.reload_crds()
        elif key == ord("c"):
            if self.args.crds_file:
                self.set_message("Cluster switching is unavailable in file mode.")
            else:
                self.open_clusters()
        elif key == ord("i"):
            if self.args.crds_file:
                self.set_message("Source file: %s" % self.args.crds_file)
            else:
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
        elif key == curses.KEY_HOME:
            cursor = 0
        elif key == curses.KEY_END:
            cursor = max(0, len(rows) - 1)
        elif target == "schema" and key == ord("d"):
            self.description_node = rows[cursor][1]
            self.description_scroll = 0
            self.stack.append(self.view)
            self.view = "description"
        elif target == "schema" and key in (ord("+"), ord("-")):
            expanded = key == ord("+")
            pending = [rows[cursor][1]]
            while pending:
                node = pending.pop()
                node.expanded = expanded
                pending.extend(node.children)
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
        elif key == curses.KEY_HOME:
            self.instance_cursor = 0
        elif key == curses.KEY_END:
            self.instance_cursor = max(0, len(self.instances) - 1)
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
        if key == curses.KEY_HOME:
            self.json_scroll = 0
        elif key == curses.KEY_END:
            self.json_scroll = sys.maxsize
        elif key in (curses.KEY_UP, ord("k")):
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

    def handle_description_key(self, key: int) -> None:
        if key == curses.KEY_HOME:
            self.description_scroll = 0
        elif key == curses.KEY_END:
            self.description_scroll = sys.maxsize
        elif key in (curses.KEY_UP, ord("k")):
            self.description_scroll = max(0, self.description_scroll - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.description_scroll += 1
        elif key in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            height, _ = self.stdscr.getmaxyx()
            page = max(1, height - 7)
            step = page if key == curses.KEY_NPAGE else -page
            self.description_scroll = max(0, self.description_scroll + step)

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
        elif self.view == "description":
            self.draw_description(height, width)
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
        right = "source: file" if self.args.crds_file else "context: %s" % (self.context or "-")
        self.safe_add(0, 1, title, self.attr(C.HEADER, curses.A_BOLD))
        self.safe_add(0, max(1, width - len(right) - 2), right, self.attr(C.MUTED))
        self.safe_add(1, 0, "-" * max(0, width - 1), self.attr(C.MUTED))

    def draw_footer(self, height: int, width: int) -> None:
        if height < 3:
            return
        upper = "-" * max(0, width - 1)
        if self.loading:
            text = self.message or "Loading..."
            attr = self.attr(C.ACCENT)
        elif self.filter_mode:
            upper = "/ Enter Esc: navigate results | Backspace: erase | Ctrl+C: quit"
            available = max(0, width - 3)
            text = "/" + (self.filter_text[-available:] if available else "")
            attr = self.attr(C.ACCENT)
        elif self.message:
            text = self.message
            attr = self.attr(C.ERROR if self.error else C.ACCENT)
        else:
            actions, details = self.footer_help()
            text = " | ".join((actions, "? less" if self.help_full else "? help"))
            if self.help_full:
                upper = " | ".join(part for part in (details, "p plugin", "q quit") if part)
            attr = self.attr(C.MUTED)
        self.safe_add(height - 2, 0, shorten(upper, width - 1), self.attr(C.MUTED))
        self.safe_add(height - 1, 1, shorten(text, width - 2), attr)

    def footer_help(self) -> Tuple[str, str]:
        if self.view == "crds":
            source = "r reread file | i source file" if self.args.crds_file else "r refresh | c contexts | i cluster info | F9 k9s"
            return "/ filter | Enter open | PgUp/PgDn | Home/End", "↑↓ j/k move | " + source
        if self.view == "crd":
            if self.crd_tab == 0:
                actions = ["F6 original"]
                for key, name in (("F7", "OPUS"), ("F8", "NLLB")):
                    if name not in self.translation_errors:
                        actions.append("%s %s" % (key, name))
                actions.extend(("d details", "+/- branch", "Space", "Tab"))
                return (
                    " | ".join(actions),
                    "↑↓ j/k move | PgUp/PgDn | Home/End | ←/→ tabs | Esc back",
                )
            if self.crd_tab == 1:
                if self.args.crds_file:
                    return "Instances unavailable in file mode | Tab switch", "←/→ tabs | Esc back"
                return (
                    "Enter open instance | r reload | Tab switch | Esc back",
                    "↑↓ j/k move | PgUp/PgDn jump 10 | Home/End jump | ←/→ tabs",
                )
        if self.view in ("crd", "cr"):
            actions = "↑↓ scroll | Tab switch | Esc back"
            if self.view == "cr" and self.cr_tab == 0:
                actions = "Space toggle node | ↑↓ move | Tab switch | Esc back"
            details = "j/k | PgUp/PgDn jump 10 | ←/→ tabs"
            if self.view == "crd" or self.cr_tab != 2:
                details += " | Home/End jump"
            return actions, details
        if self.view == "clusters":
            return "↑↓ select context | Enter switch | Esc back", "j/k move"
        if self.view == "description":
            return "↑↓ scroll | PgUp/PgDn | Home/End | Esc back", "j/k scroll | b back"
        return "↑↓ scroll | Esc back", "j/k scroll"

    def draw_description(self, height: int, width: int) -> None:
        node = self.description_node
        if node is None:
            return
        title = "%s <%s>" % (node.label, node.kind) if node.kind else node.label
        self.safe_add(2, 1, shorten(title, width - 2), self.attr(C.HEADER, curses.A_BOLD))
        wrapper = textwrap.TextWrapper(width=max(1, width - 2), break_on_hyphens=False)
        lines = []
        for line in (node.detail or "No description for this field.").splitlines():
            lines.extend(wrapper.wrap(line) or [""])
        self.description_scroll = self.draw_lines(4, height - 3, width, lines, self.description_scroll)

    def draw_crds(self, height: int, width: int) -> None:
        title = "CRD catalog"
        if self.filter_text:
            title += " filter=%r" % self.filter_text
        self.safe_add(2, 1, title, self.attr(C.HEADER, curses.A_BOLD))
        if self.loading:
            self.safe_add(4, 3, self.message, self.attr(C.ACCENT))
            return
        if self.crd_load_error:
            self.safe_add(4, 3, "Could not load CRDs.", self.attr(C.ERROR))
            reason = textwrap.wrap(self.crd_load_error, max(1, width - 4))
            for y, line in enumerate(reason[:max(0, height - 7)], 5):
                self.safe_add(y, 3, line, self.attr(C.ERROR))
            return
        if not self.filtered_crds:
            if self.filter_error:
                self.safe_add(4, 3, "Invalid regex: %s" % self.filter_error, self.attr(C.ERROR))
                return
            if self.crds:
                message = "No matches for this filter."
            elif self.args.crds_file:
                message = "No CRDs found in the file. The items list is empty."
            else:
                message = "No CRDs found. The cluster returned an empty list."
            self.safe_add(4, 3, message, self.attr(C.MUTED))
            return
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
            self.CRD_TABLE_TOP,
            height - self.CRD_TABLE_BOTTOM_MARGIN,
            width,
            ["KIND", "FULL NAME", "SCOPE", "VERSION", "CRS"],
            rows,
            self.crd_cursor,
            self.crd_scroll,
            [0.24, 0.43, 0.12, 0.12, 0.09],
        )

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
                self.schema_scroll = self.draw_schema_tree(
                    5,
                    height - 3,
                    width,
                    self.schema_root,
                    self.schema_cursor,
                    self.schema_scroll,
                )
        elif self.crd_tab == 1:
            if self.args.crds_file:
                self.safe_add(5, 3, "Instances are unavailable in file mode.", self.attr(C.MUTED))
                return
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
            detail_text = "  " + detail if detail else ""
            attr = self.attr(C.SELECT) if idx == cursor else 0
            line = shorten(prefix + node.label + type_text + detail_text, width - 2)
            self.safe_add(y, 1, line, attr)
        return scroll

    def draw_schema_tree(
        self, top: int, bottom: int, width: int, root: TreeNode, cursor: int, scroll: int
    ) -> int:
        rows = flatten_tree(root)
        height = max(1, bottom - top)
        available = max(1, width - 2)
        cursor = min(cursor, len(rows) - 1)

        def layout(index: int) -> Tuple[str, str, str, int, List[str]]:
            depth, node = rows[index]
            icon = ("-" if node.expanded else "+") if node.children else " "
            prefix = ("> " if index == cursor else "  ") + "  " * depth + icon + " "
            type_text = " <%s>" % node.kind if node.kind else ""
            detail_column = len(prefix + node.label + type_text) + 2
            # Keep some room for prose in narrow terminals and at deep nesting levels.
            if detail_column > available - min(20, available // 3):
                detail_column = min(len(prefix), available // 3)
                lines = [""]
            else:
                lines = []
            if node.detail:
                wrapper = textwrap.TextWrapper(width=available - detail_column, break_on_hyphens=False)
                for paragraph in node.detail.splitlines():
                    lines.extend(wrapper.wrap(paragraph) or [""])
            return prefix, node.label, type_text, detail_column, lines or [""]

        selected_layout = layout(cursor)
        used = min(height, len(selected_layout[-1]))
        first = cursor
        while first > scroll and used < height:
            preceding = len(layout(first - 1)[-1])
            if used + preceding > height:
                break
            used += preceding
            first -= 1

        y = top
        for index in range(first, len(rows)):
            if y >= bottom:
                break
            selected = index == cursor
            prefix, name, kind, column, details = selected_layout if selected else layout(index)
            text_color = C.SCHEMA_SELECTED_TEXT if selected else C.MUTED
            name_color = C.SCHEMA_SELECTED_NAME if selected else C.ACCENT
            type_color = C.SCHEMA_SELECTED_TYPE if selected else C.HEADER
            selection = curses.A_REVERSE if selected and not curses.has_colors() else 0
            text_attr = self.attr(text_color, selection)
            for offset, detail in enumerate(details):
                if y >= bottom:
                    break
                if selected:
                    self.safe_add(y, 1, " " * available, text_attr)
                if offset == 0:
                    remaining = shorten(prefix + name + kind, available)
                    x = 1
                    for segment, color in ((prefix, text_color), (name, name_color), (kind, type_color)):
                        if remaining and segment:
                            self.safe_add(y, x, remaining[:len(segment)], self.attr(color, selection))
                            remaining = remaining[len(segment):]
                            _, x = self.stdscr.getyx()
                if detail:
                    self.safe_add(y, 1 + column, detail, text_attr)
                y += 1
        return first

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
    parser.add_argument(
        "--translation-dir", type=Path, default=Path(__file__).resolve().parent, metavar="DIR",
        help="Directory containing .translation-libs and the models (default: script directory)",
    )
    parser.add_argument("--beam-size", type=int, default=4, metavar="N",
                        help="Translation beam width, a positive integer (default: %(default)s)")
    parser.add_argument("--debug", action="store_true", help="Print kubectl commands to stderr")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--crds-file", metavar="FILE", help="Browse CRDs from a JSON file")
    mode.add_argument("--export-crds", metavar="FILE", help="Export all cluster CRDs to a new JSON file")
    mode.add_argument(
        "--print-k9s-plugin",
        action="store_true",
        help="Print a k9s plugin snippet for this script and exit",
    )
    parser.add_argument("--version", action="version", version="%s %s" % (APP_NAME, __VERSION__))
    args = parser.parse_args(argv)
    if args.beam_size < 1:
        parser.error("--beam-size must be at least 1")
    return args


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.print_k9s_plugin:
        print(plugin_yaml(os.path.abspath(sys.argv[0])), end="")
        return 0
    try:
        if args.export_crds:
            client = Kubectl(args.kubeconfig, args.context, args.timeout, args.debug)
            count = export_crds(client, args.export_crds)
            print("Exported %d CRDs to %s" % (count, args.export_crds))
            return 0
        curses.wrapper(lambda stdscr: Tui(stdscr, args).run())
    except KeyboardInterrupt:
        return 130
    except (KubectlError, OSError) as exc:
        sys.stderr.write("CRD Wizard: %s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
