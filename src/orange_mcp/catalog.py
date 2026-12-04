"""Full Orange3 widget catalog, built-in/remote datasets, and add-on manager."""

from __future__ import annotations

import importlib.metadata
import inspect
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

from ._helpers import json_safe, load_table, summarize_table


def list_categories(registry: Any) -> dict[str, Any]:
    """List every category discovered in the Orange widget registry."""
    categories = []
    for cat in sorted(registry.categories(), key=lambda c: (getattr(c, "priority", 0), c.name)):
        widgets = registry.widgets(cat.name)
        categories.append(
            {
                "name": cat.name,
                "description": getattr(cat, "description", "") or "",
                "priority": getattr(cat, "priority", 0),
                "hidden": bool(getattr(cat, "hidden", False)),
                "widget_count": len(widgets),
            }
        )
    return {
        "category_count": len(categories),
        "total_widgets": len(registry.widgets()),
        "categories": categories,
    }


def _widget_to_dict(desc: Any) -> dict[str, Any]:
    return {
        "name": desc.name,
        "qualified_name": desc.qualified_name,
        "category": getattr(desc, "category", None),
        "project_name": getattr(desc, "project_name", None),
        "version": getattr(desc, "version", None),
        "description": getattr(desc, "description", "") or "",
        "keywords": list(getattr(desc, "keywords", ()) or ()),
        "priority": getattr(desc, "priority", 0),
        "inputs": [
            {
                "name": inp.name,
                "types": list(inp.types),
                "single": bool(getattr(inp, "single", False)),
                "default": bool(getattr(inp, "default", False)),
                "explicit": bool(getattr(inp, "explicit", False)),
            }
            for inp in getattr(desc, "inputs", ()) or ()
        ],
        "outputs": [
            {
                "name": out.name,
                "types": list(out.types),
                "dynamic": bool(getattr(out, "dynamic", False)),
                "default": bool(getattr(out, "default", False)),
                "explicit": bool(getattr(out, "explicit", False)),
            }
            for out in getattr(desc, "outputs", ()) or ()
        ],
    }


def resolve_widget_description(registry: Any, widget_name_or_qname: str) -> Any:
    """Resolve a ``WidgetDescription`` by qualified name, exact name, or unique substring."""
    key = widget_name_or_qname.strip()
    if registry.has_widget(key):
        return registry.widget(key)

    lower = key.lower()
    widgets = list(registry.widgets())

    exact_qname = [w for w in widgets if w.qualified_name.lower() == lower]
    if len(exact_qname) == 1:
        return exact_qname[0]

    def _prefer_active(matches: list[Any]) -> list[Any]:
        if len(matches) <= 1:
            return matches
        active = [
            w for w in matches if not getattr(w, "hidden", False) and ".obsolete." not in w.qualified_name.lower()
        ]
        return active or matches

    exact_name = _prefer_active([w for w in widgets if w.name.strip().lower() == lower])
    if len(exact_name) == 1:
        return exact_name[0]
    if len(exact_name) > 1:
        opts = ", ".join(f"{w.name} ({w.qualified_name})" for w in exact_name)
        raise ValueError(f"Multiple widgets match {widget_name_or_qname!r}; use qualified_name: {opts}")

    partial = _prefer_active([w for w in widgets if lower in w.name.lower() or lower in w.qualified_name.lower()])
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        opts = ", ".join(f"{w.name} ({w.qualified_name})" for w in partial[:10])
        raise ValueError(f"Ambiguous widget {widget_name_or_qname!r}; matches include: {opts}")

    raise ValueError(f"Widget {widget_name_or_qname!r} not found in the Orange registry.")


def search_widgets(
    registry: Any,
    query: str | None = None,
    category: str | None = None,
    input_type: str | None = None,
    output_type: str | None = None,
    limit: int = 80,
) -> dict[str, Any]:
    """Filter the live Orange widget catalog by keyword, category, or channel types."""
    q_low = query.strip().lower() if query else None
    c_low = category.strip().lower() if category else None
    in_low = input_type.strip().lower() if input_type else None
    out_low = output_type.strip().lower() if output_type else None

    matches: list[dict[str, Any]] = []
    for desc in sorted(registry.widgets(), key=lambda w: (str(w.category or ""), getattr(w, "priority", 0), w.name)):
        if c_low and str(desc.category or "").lower() != c_low:
            continue
        if in_low:
            in_types = [t.lower() for inp in desc.inputs for t in inp.types]
            if not any(in_low in t for t in in_types):
                continue
        if out_low:
            out_types = [t.lower() for out in desc.outputs for t in out.types]
            if not any(out_low in t for t in out_types):
                continue
        if q_low:
            haystack = " ".join(
                [
                    desc.name,
                    desc.qualified_name,
                    str(desc.category or ""),
                    str(desc.description or ""),
                    " ".join(str(k) for k in (desc.keywords or ())),
                ]
            ).lower()
            if q_low not in haystack:
                continue
        matches.append(_widget_to_dict(desc))

    total = len(matches)
    return {
        "total_matched": total,
        "returned": len(matches[:limit]),
        "widgets": matches[:limit],
    }


def describe_widget(
    registry: Any,
    widget_name_or_qname: str,
    include_settings_schema: bool = True,
    include_source: bool = False,
) -> dict[str, Any]:
    """Return full signal, setting schema, export, and class metadata for any Orange widget."""
    from orangecanvas.utils import name_lookup

    desc = resolve_widget_description(registry, widget_name_or_qname)
    info = _widget_to_dict(desc)
    info["replaces"] = list(getattr(desc, "replaces", ()) or ())

    try:
        cls = name_lookup(desc.qualified_name)
    except Exception as exc:
        info["class_load_error"] = f"{type(exc).__name__}: {exc}"
        return info

    info["class_name"] = cls.__name__
    info["docstring"] = inspect.getdoc(cls) or ""
    graph_name = getattr(cls, "graph_name", None)
    info["supports_vector_graph_export"] = bool(graph_name)
    if graph_name:
        info["graph_name"] = str(graph_name)
        exts: list[str] = []
        for writer in getattr(cls, "graph_writers", ()) or ():
            for ext in getattr(writer, "EXTENSIONS", ()) or ():
                if ext not in exts:
                    exts.append(ext)
        info["graph_export_extensions"] = exts

    if include_settings_schema:
        handler = getattr(cls, "settingsHandler", None)
        known = getattr(handler, "known_settings", None)
        schema: list[dict[str, Any]] = []
        if isinstance(known, dict):
            for key, setting in known.items():
                default_val = getattr(setting, "default", None)
                schema.append(
                    {
                        "key": str(key),
                        "default": json_safe(default_val),
                        "schema_only": bool(getattr(setting, "schema_only", False)),
                    }
                )
        info["settings_schema"] = schema

    if include_source:
        try:
            src_file = inspect.getsourcefile(cls)
            info["source_file"] = str(src_file) if src_file else None
        except Exception:
            info["source_file"] = None

    return info


def list_datasets(
    include_remote: bool = False,
    search: str | None = None,
    language: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List built-in Orange datasets, cached local datasets, and optionally datasets.biolab.si."""
    import Orange

    q = search.strip().lower() if search else None
    builtin_dir = Path(Orange.__file__).parent / "datasets"
    builtin: list[dict[str, Any]] = []
    if builtin_dir.is_dir():
        for p in sorted(builtin_dir.iterdir()):
            if p.suffix.lower() in {".tab", ".csv", ".tsv", ".dst", ".basket"}:
                if q and q not in p.name.lower():
                    continue
                builtin.append(
                    {
                        "id": p.stem,
                        "filename": p.name,
                        "path": str(p),
                        "size_bytes": p.stat().st_size,
                    }
                )

    result: dict[str, Any] = {
        "builtin_datasets": builtin,
        "local_cached": [],
        "remote_datasets": [],
    }

    try:
        from Orange.misc.environ import data_dir
        from serverfiles import LocalFiles

        local_dir = os.path.join(data_dir(), "datasets")
        for fpath, meta in sorted(LocalFiles(local_dir).allinfo().items()):
            fid = "/".join(fpath)
            title = str(meta.get("title", fid))
            if q and q not in fid.lower() and q not in title.lower():
                continue
            result["local_cached"].append(
                {
                    "id": fid,
                    "title": title,
                    "instances": meta.get("instances"),
                    "variables": meta.get("variables"),
                    "target": meta.get("target"),
                    "language": meta.get("language"),
                    "tags": meta.get("tags", []),
                }
            )
    except Exception as exc:
        result["local_cache_error"] = str(exc)

    if include_remote:
        try:
            from serverfiles import ServerFiles

            remote_items: list[dict[str, Any]] = []
            for fpath, meta in sorted(ServerFiles("https://datasets.biolab.si/").allinfo().items()):
                fid = "/".join(fpath)
                title = str(meta.get("title", fid))
                lang = meta.get("language")
                if language and lang and str(lang).lower() != language.strip().lower():
                    continue
                tags = meta.get("tags", []) or []
                if q:
                    hay = " ".join([fid, title, str(meta.get("description", "")), " ".join(tags)]).lower()
                    if q not in hay:
                        continue
                remote_items.append(
                    {
                        "id": fid,
                        "title": title,
                        "instances": meta.get("instances"),
                        "variables": meta.get("variables"),
                        "target": meta.get("target"),
                        "size": meta.get("size"),
                        "language": lang,
                        "tags": tags,
                    }
                )
            result["remote_total"] = len(remote_items)
            result["remote_datasets"] = remote_items[:limit]
        except Exception as exc:
            result["remote_error"] = f"{type(exc).__name__}: {exc}"

    return result


def fetch_dataset(
    name_or_id: str,
    output_path: str | None = None,
    export_format: str = "tab",
    sample_rows: int = 5,
) -> dict[str, Any]:
    """Load a built-in or remote Orange dataset, optionally export it, and summarize its schema."""
    import Orange

    key = name_or_id.strip()
    local_file: Path | None = None

    # 1. Local file or built-in Orange dataset (`iris`, `titanic`, etc.)
    candidate = Path(key)
    if candidate.exists():
        local_file = candidate.resolve()
        table = load_table(str(local_file))
    else:
        builtin_dir = Path(Orange.__file__).parent / "datasets"
        matched_builtin = [p for p in builtin_dir.glob("*") if p.stem.lower() == key.lower() or p.name.lower() == key.lower()]
        if matched_builtin and matched_builtin[0].suffix.lower() in {".tab", ".csv", ".tsv", ".basket"}:
            local_file = matched_builtin[0]
            table = load_table(str(local_file))
        else:
            # 2. Try ServerFiles (`datasets.biolab.si`)
            from Orange.misc.environ import data_dir
            from serverfiles import LocalFiles, ServerFiles

            remote = ServerFiles("https://datasets.biolab.si/")
            allinfo = remote.allinfo()
            target_tuple: tuple[str, ...] | None = None
            low = key.lower()
            for fpath, meta in allinfo.items():
                fid = "/".join(fpath)
                title = str(meta.get("title", ""))
                if fid.lower() == low or fpath[-1].lower() == low or title.lower() == low:
                    target_tuple = fpath
                    break
            if target_tuple is None:
                # Fallback to Table(key) in case Orange resolves an alias
                table = load_table(key)
            else:
                local_dir = os.path.join(data_dir(), "datasets")
                dl = LocalFiles(local_dir, serverfiles=remote).localpath_download(*target_tuple)
                local_file = Path(dl).resolve()
                table = load_table(str(local_file))

    out_written: str | None = None
    if output_path:
        out = Path(output_path).resolve()
        if not out.suffix:
            ext = export_format.lstrip(".").lower()
            out = out.with_suffix(f".{ext}")
        out.parent.mkdir(parents=True, exist_ok=True)
        table.save(str(out))
        out_written = str(out)

    summary = summarize_table(table, sample_rows=sample_rows)
    return {
        "dataset": key,
        "source_path": str(local_file) if local_file else None,
        "exported_path": out_written,
        **summary,
    }


def _installed_orange_packages() -> dict[str, dict[str, Any]]:
    installed: dict[str, dict[str, Any]] = {}
    eps = importlib.metadata.entry_points()
    widget_eps = eps.select(group="orange.widgets") if hasattr(eps, "select") else eps.get("orange.widgets", [])
    ep_by_dist: dict[str, list[str]] = {}
    for ep in widget_eps:
        dist_name = getattr(getattr(ep, "dist", None), "name", None)
        if dist_name:
            ep_by_dist.setdefault(dist_name.lower(), []).append(f"{ep.name}={ep.value}")

    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name", "")
        low = name.lower()
        if low.startswith(("orange3", "orange-")) or low in ep_by_dist:
            installed[low] = {
                "name": name,
                "version": dist.version,
                "summary": dist.metadata.get("Summary", ""),
                "widget_entry_points": ep_by_dist.get(low, []),
            }
    return installed


def list_addons(include_official_registry: bool = True) -> dict[str, Any]:
    """List installed Orange add-ons and optionally compare against biolab's official registry."""
    installed = _installed_orange_packages()
    result: dict[str, Any] = {
        "installed_count": len(installed),
        "installed_packages": sorted(installed.values(), key=lambda d: d["name"].lower()),
        "official_addons": [],
    }
    if not include_official_registry:
        return result

    try:
        from Orange.canvas.config import OFFICIAL_ADDON_LIST

        with urllib.request.urlopen(OFFICIAL_ADDON_LIST, timeout=10) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        addons_out: list[dict[str, Any]] = []
        for item in raw:
            info = item.get("info", {})
            pkg_name = str(info.get("name", ""))
            inst = installed.get(pkg_name.lower())
            addons_out.append(
                {
                    "name": pkg_name,
                    "latest_version": info.get("version"),
                    "installed": inst is not None,
                    "installed_version": inst["version"] if inst else None,
                    "requires_python": info.get("requires_python"),
                    "summary": info.get("summary", ""),
                }
            )
        result["official_addons"] = sorted(addons_out, key=lambda d: d["name"].lower())
    except Exception as exc:
        result["official_registry_error"] = f"{type(exc).__name__}: {exc}"
    return result


def install_addon(
    package_names: list[str],
    allow_official_only: bool = True,
    on_installed: Any = None,
) -> dict[str, Any]:
    """Install one or more official Orange add-ons into the server's Python environment."""
    cleaned = [p.strip() for p in package_names if p and p.strip()]
    if not cleaned:
        raise ValueError("At least one add-on package name is required.")

    if allow_official_only:
        from Orange.canvas.config import OFFICIAL_ADDON_LIST

        with urllib.request.urlopen(OFFICIAL_ADDON_LIST, timeout=10) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        allowed = {str(item.get("info", {}).get("name", "")).lower(): str(item["info"]["name"]) for item in raw if item.get("info", {}).get("name")}
        invalid = [p for p in cleaned if p.lower() not in allowed]
        if invalid:
            raise ValueError(
                f"Packages not in Orange's official add-on list ({invalid}). "
                "Set allow_official_only=False to override."
            )
        cleaned = [allowed[p.lower()] for p in cleaned]

    uv_exe = shutil.which("uv")
    if uv_exe:
        cmd = [uv_exe, "pip", "install", "--python", sys.executable, *cleaned]
    else:
        cmd = [sys.executable, "-m", "pip", "install", *cleaned]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Add-on installation failed (exit {proc.returncode}):\n{proc.stderr or proc.stdout}"
        )

    if callable(on_installed):
        on_installed()

    installed_now = _installed_orange_packages()
    return {
        "installed_requested": cleaned,
        "command": cmd,
        "versions": {p: (installed_now.get(p.lower(), {}).get("version")) for p in cleaned},
        "stdout_tail": "\n".join((proc.stdout or "").splitlines()[-15:]),
        "stderr_tail": "\n".join((proc.stderr or "").splitlines()[-15:]),
    }
