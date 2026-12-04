"""Pure-Python `.ows` workflow parser, inspector, and path-patching utilities.

Inspection avoids `pickle.loads()` so untrusted `.ows` workflows can be audited
(including referenced file paths and embedded Python Script contents) without
executing arbitrary pickle opcodes.
"""

from __future__ import annotations

import ast
import base64
import pickletools
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_INTERESTING_PICKLE_KEYS = {
    "abspath",
    "relpath",
    "sw_path",
    "lx_path",
    "scriptText",
    "language",
    "normalization",
    "wlocal",
    "wglobal",
    "autocommit",
    "auto_apply",
    "auto_commit",
    "n_folds",
    "n_repeats",
    "learner_name",
    "show_tokens",
    "cvar",
}

_PATH_KEY_HINTS = {"abspath", "sw_path", "lx_path"}


@dataclass
class NodeInfo:
    id: str
    name: str
    title: str
    qualified_name: str
    project_name: str
    version: str
    position: str
    properties_format: str | None = None
    autocommit: bool | None = None
    referenced_paths: list[str] = field(default_factory=list)
    missing_paths: list[str] = field(default_factory=list)
    script_text: str | None = None
    summary_settings: dict[str, Any] = field(default_factory=dict)


@dataclass
class LinkInfo:
    id: str
    source_node_id: str
    sink_node_id: str
    source_channel: str
    sink_channel: str
    enabled: bool


@dataclass
class OwsWorkflowSummary:
    path: str
    version: str
    title: str
    description: str
    nodes: list[NodeInfo]
    links: list[LinkInfo]
    missing_files: list[dict[str, str]]
    python_scripts: list[dict[str, str]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _scan_pickle_safely(raw_bytes: bytes) -> dict[str, Any]:
    """Extract primitive string/bool/int metadata from a pickle stream without unpickling."""
    extracted: dict[str, Any] = {}
    paths: list[str] = []
    last_key: str | None = None

    try:
        ops = list(pickletools.genops(raw_bytes))
    except Exception:
        return {"settings": {}, "paths": []}

    for idx, (opcode, arg, _pos) in enumerate(ops):
        name = opcode.name
        # Skip module/class name pairs pushed right before STACK_GLOBAL
        next_is_global = idx + 1 < len(ops) and ops[idx + 1][0].name == "STACK_GLOBAL"
        next2_is_global = idx + 2 < len(ops) and ops[idx + 2][0].name == "STACK_GLOBAL"
        if "UNICODE" in name and isinstance(arg, str):
            if next_is_global or next2_is_global:
                continue
            if last_key in _PATH_KEY_HINTS and arg:
                if _looks_like_file_path(arg):
                    paths.append(arg)
                    extracted.setdefault(last_key, arg)
                last_key = None
            elif last_key in _INTERESTING_PICKLE_KEYS:
                extracted.setdefault(last_key, arg)
                last_key = None
            else:
                if arg in _INTERESTING_PICKLE_KEYS:
                    last_key = arg
                elif _looks_like_file_path(arg) and arg not in paths:
                    paths.append(arg)
        elif name in {"NEWTRUE", "NEWFALSE"}:
            val = name == "NEWTRUE"
            if last_key in _INTERESTING_PICKLE_KEYS:
                extracted.setdefault(last_key, val)
            last_key = None
        elif "INT" in name and isinstance(arg, int):
            if last_key in _INTERESTING_PICKLE_KEYS:
                extracted.setdefault(last_key, arg)
            last_key = None
        elif name not in {"MEMOIZE", "BINGET", "LONG_BINGET", "BINPUT", "LONG_BINPUT", "MARK"}:
            if name in {"NONE", "EMPTY_DICT", "EMPTY_LIST", "EMPTY_TUPLE", "TUPLE", "TUPLE1", "TUPLE2", "TUPLE3", "SETITEM", "SETITEMS", "APPEND", "APPENDS", "BUILD", "REDUCE"}:
                last_key = None

    return {"settings": extracted, "paths": _dedupe_preserve(paths)}


def _looks_like_file_path(value: str) -> bool:
    if not value or len(value) > 400 or "\n" in value:
        return False
    lower = value.lower()
    has_sep = "/" in value or "\\" in value
    has_ext = any(lower.endswith(ext) for ext in (".xlsx", ".xls", ".csv", ".tsv", ".tab", ".txt", ".json", ".ows"))
    return has_sep and (has_ext or (len(value) > 2 and value[1] == ":"))


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _resolve_candidate_path(raw_path: str, ows_dir: Path) -> bool:
    """Return True if raw_path exists either directly or relative to the .ows directory."""
    p = Path(raw_path)
    if p.exists():
        return True
    rel = ows_dir / p.name
    return rel.exists()


def inspect_ows(ows_path: str | Path) -> OwsWorkflowSummary:
    """Inspect an `.ows` workflow file safely without executing pickle or Qt code."""
    path = Path(ows_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Workflow file not found: {path}")

    tree = ET.parse(path)
    root = tree.getroot()
    if root.tag != "scheme":
        raise ValueError(f"Invalid .ows file (root tag is {root.tag!r}, expected 'scheme').")

    props_by_id: dict[str, tuple[str | None, str]] = {}
    for prop in root.findall("./node_properties/properties"):
        nid = prop.attrib.get("node_id", "")
        props_by_id[nid] = (prop.attrib.get("format"), (prop.text or "").strip())

    nodes: list[NodeInfo] = []
    missing_files: list[dict[str, str]] = []
    python_scripts: list[dict[str, str]] = []

    for node_el in root.findall("./nodes/node"):
        nid = node_el.attrib.get("id", "")
        name = node_el.attrib.get("name", "")
        title = node_el.attrib.get("title", name)
        qname = node_el.attrib.get("qualified_name", "")
        project_name = node_el.attrib.get("project_name", "")
        version = node_el.attrib.get("version", "")
        position = node_el.attrib.get("position", "")

        fmt, raw_prop = props_by_id.get(nid, (None, ""))
        autocommit: bool | None = None
        script_text: str | None = None
        referenced_paths: list[str] = []
        summary_settings: dict[str, Any] = {}

        if fmt == "literal" and raw_prop:
            try:
                data = ast.literal_eval(raw_prop)
            except Exception:
                data = {}
            if isinstance(data, dict):
                for key in ("autocommit", "auto_apply", "auto_commit"):
                    if isinstance(data.get(key), bool):
                        autocommit = data[key]
                if isinstance(data.get("scriptText"), str):
                    script_text = data["scriptText"]
                for key in ("wlocal", "wglobal", "normalization"):
                    if key in data:
                        summary_settings[key] = data[key]
                if "storedsettings" in data and isinstance(data["storedsettings"], dict):
                    pps = data["storedsettings"].get("preprocessors", [])
                    summary_settings["preprocessors"] = [
                        {"name": pp_name, "params": {k: v for k, v in (pp_params or {}).items() if k != "sw_list" and k != "lx_list"}}
                        for pp_name, pp_params in pps
                    ]
                    for _pp_name, pp_params in pps:
                        if isinstance(pp_params, dict):
                            for pkey in ("sw_path", "lx_path"):
                                pval = pp_params.get(pkey)
                                if isinstance(pval, str) and pval:
                                    referenced_paths.append(pval)
        elif fmt == "pickle" and raw_prop:
            try:
                raw_bytes = base64.b64decode(raw_prop)
            except Exception:
                raw_bytes = b""
            if raw_bytes:
                scanned = _scan_pickle_safely(raw_bytes)
                referenced_paths.extend(scanned["paths"])
                summary_settings.update(scanned["settings"])
                for key in ("autocommit", "auto_apply", "auto_commit"):
                    if isinstance(scanned["settings"].get(key), bool):
                        autocommit = scanned["settings"][key]

        referenced_paths = _dedupe_preserve(referenced_paths)
        missing_paths = [p for p in referenced_paths if not _resolve_candidate_path(p, path.parent)]
        for mp in missing_paths:
            missing_files.append({"node_id": nid, "node_title": title, "path": mp})
        if script_text is not None:
            python_scripts.append({"node_id": nid, "node_title": title, "script": script_text})

        nodes.append(
            NodeInfo(
                id=nid,
                name=name,
                title=title,
                qualified_name=qname,
                project_name=project_name,
                version=version,
                position=position,
                properties_format=fmt,
                autocommit=autocommit,
                referenced_paths=referenced_paths,
                missing_paths=missing_paths,
                script_text=script_text,
                summary_settings=summary_settings,
            )
        )

    links = [
        LinkInfo(
            id=link_el.attrib.get("id", ""),
            source_node_id=link_el.attrib.get("source_node_id", ""),
            sink_node_id=link_el.attrib.get("sink_node_id", ""),
            source_channel=link_el.attrib.get("source_channel", ""),
            sink_channel=link_el.attrib.get("sink_channel", ""),
            enabled=link_el.attrib.get("enabled", "true") == "true",
        )
        for link_el in root.findall("./links/link")
    ]

    return OwsWorkflowSummary(
        path=str(path),
        version=root.attrib.get("version", ""),
        title=root.attrib.get("title", ""),
        description=root.attrib.get("description", ""),
        nodes=nodes,
        links=links,
        missing_files=missing_files,
        python_scripts=python_scripts,
    )


def _match_override(
    node_id: str,
    node_name: str,
    node_title: str,
    overrides: dict[str, str],
) -> str | None:
    if node_id in overrides:
        return overrides[node_id]
    lower_map = {k.strip().lower(): v for k, v in overrides.items()}
    for candidate in (node_title.strip().lower(), node_name.strip().lower()):
        if candidate in lower_map:
            return lower_map[candidate]
    return None


def prepare_ows(
    source_path: str | Path,
    output_path: str | Path,
    file_overrides: dict[str, str] | None = None,
    enable_autocommit: bool = False,
) -> dict[str, Any]:
    """Create a patched copy of an `.ows` workflow with updated local file paths.

    `file_overrides` maps node ID, widget title, or widget name -> replacement file path.
    When `enable_autocommit` is True, nodes with `autocommit=False` are switched to `True`.
    """
    src = Path(source_path).resolve()
    dst = Path(output_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Source workflow not found: {src}")

    from orangecanvas.scheme.readwrite import dumps, loads
    from orangewidget.utils.filedialogs import RecentPath

    tree = ET.parse(src)
    root = tree.getroot()
    nodes_meta = {
        n.attrib.get("id", ""): (n.attrib.get("name", ""), n.attrib.get("title", ""))
        for n in root.findall("./nodes/node")
    }
    overrides = file_overrides or {}
    updated_nodes: list[dict[str, Any]] = []

    for prop in root.findall("./node_properties/properties"):
        nid = prop.attrib.get("node_id", "")
        fmt = prop.attrib.get("format", "literal")
        node_name, node_title = nodes_meta.get(nid, ("", ""))
        override_path = _match_override(nid, node_name, node_title, overrides)
        needs_autocommit = enable_autocommit and fmt == "literal" and "'autocommit': False" in (prop.text or "")

        if override_path is None and not needs_autocommit:
            if not enable_autocommit or fmt != "pickle":
                continue

        raw_text = (prop.text or "").strip()
        if not raw_text:
            continue

        data = loads(raw_text, fmt)
        changed = False
        change_notes: list[str] = []

        if enable_autocommit and isinstance(data, dict):
            for key in ("autocommit", "auto_apply", "auto_commit"):
                if data.get(key) is False:
                    data[key] = True
                    changed = True
                    change_notes.append(f"{key}=True")

        if override_path is not None and isinstance(data, dict):
            resolved = str(Path(override_path).resolve())
            search_paths = [("basedir", str(dst.parent))]
            rp = RecentPath.create(resolved, search_paths)

            if "active_path" in data:
                data["active_path"] = rp
                recent = [p for p in data.get("recent_paths", []) if getattr(p, "abspath", None) != resolved]
                data["recent_paths"] = [rp] + recent
                changed = True
                change_notes.append(f"active_path={resolved}")

            if "recent_files" in data and isinstance(data["recent_files"], list):
                data["recent_files"] = [resolved] + [x for x in data["recent_files"] if x != resolved]
                changed = True
                change_notes.append(f"recent_files[0]={resolved}")

            if isinstance(data.get("storedsettings"), dict):
                for pp_name, pp_params in data["storedsettings"].get("preprocessors", []):
                    if pp_name == "preprocess.filter" and isinstance(pp_params, dict):
                        pp_params["sw_path"] = rp
                        pp_params["sw_list"] = [rp]
                        changed = True
                        change_notes.append(f"sw_path={resolved}")

        if changed:
            from orangecanvas.scheme.readwrite import literal_dumps

            use_pickle = fmt == "pickle"
            if not use_pickle:
                try:
                    literal_dumps(data)
                except (TypeError, ValueError):
                    use_pickle = True
            target_fmt = "pickle" if use_pickle else "literal"
            serialized, used_fmt = dumps(data, format=target_fmt, pickle_fallback=True)
            prop.text = serialized
            prop.attrib["format"] = used_fmt
            updated_nodes.append({"node_id": nid, "title": node_title, "changes": change_notes})

    dst.parent.mkdir(parents=True, exist_ok=True)
    tree.write(dst, encoding="utf-8", xml_declaration=True)
    return {
        "source_path": str(src),
        "output_path": str(dst),
        "updated_nodes": updated_nodes,
    }
