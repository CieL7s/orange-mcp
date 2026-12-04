"""Generic live Orange widget introspection, configuration, signals, report, and plot export."""

from __future__ import annotations

import html as html_lib
import pickle
import re
from pathlib import Path
from typing import Any, Callable

from ._helpers import json_safe, summarize_table


def _resolve_graph_obj(widget: Any, graph_name: str) -> Any:
    obj = widget
    for part in graph_name.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def _control_snapshot(ctrl: Any) -> dict[str, Any] | None:
    from PyQt5.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDoubleSpinBox,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QRadioButton,
        QSlider,
        QSpinBox,
        QTextEdit,
    )

    if isinstance(ctrl, QCheckBox):
        return {
            "widget_type": "QCheckBox",
            "label": ctrl.text(),
            "checked": bool(ctrl.isChecked()),
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, QRadioButton):
        return {
            "widget_type": "QRadioButton",
            "label": ctrl.text(),
            "checked": bool(ctrl.isChecked()),
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, QComboBox):
        return {
            "widget_type": "QComboBox",
            "current_index": int(ctrl.currentIndex()),
            "current_text": ctrl.currentText(),
            "items": [ctrl.itemText(i) for i in range(ctrl.count())],
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, QSpinBox):
        return {
            "widget_type": "QSpinBox",
            "value": int(ctrl.value()),
            "min": int(ctrl.minimum()),
            "max": int(ctrl.maximum()),
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, QDoubleSpinBox):
        return {
            "widget_type": "QDoubleSpinBox",
            "value": float(ctrl.value()),
            "min": float(ctrl.minimum()),
            "max": float(ctrl.maximum()),
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, QSlider):
        return {
            "widget_type": "QSlider",
            "value": int(ctrl.value()),
            "min": int(ctrl.minimum()),
            "max": int(ctrl.maximum()),
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, QLineEdit):
        return {
            "widget_type": "QLineEdit",
            "text": ctrl.text(),
            "placeholder": ctrl.placeholderText(),
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, (QPlainTextEdit, QTextEdit)):
        return {
            "widget_type": type(ctrl).__name__,
            "text_preview": ctrl.toPlainText()[:500],
            "enabled": bool(ctrl.isEnabled()),
        }
    if isinstance(ctrl, QPushButton):
        return {
            "widget_type": "QPushButton",
            "text": ctrl.text(),
            "checkable": bool(ctrl.isCheckable()),
            "checked": bool(ctrl.isChecked()) if ctrl.isCheckable() else None,
            "enabled": bool(ctrl.isEnabled()),
        }
    return None


def inspect_widget_controls(nid: str, node: Any, widget: Any) -> dict[str, Any]:
    """Introspect live settings, Qt controls, action buttons, and export capabilities of any widget."""
    from PyQt5.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDoubleSpinBox,
        QLineEdit,
        QPushButton,
        QRadioButton,
        QSlider,
        QSpinBox,
    )

    handler = getattr(widget, "settingsHandler", None)
    settings_values: dict[str, Any] = {}
    if handler is not None and hasattr(handler, "known_settings"):
        for key in handler.known_settings:
            cur = widget
            ok = True
            for part in str(key).split("."):
                if hasattr(cur, part):
                    cur = getattr(cur, part)
                else:
                    ok = False
                    break
            if ok:
                settings_values[str(key)] = json_safe(cur)

    # Named Orange gui.controls mappings when exposed on widget.controls
    named_controls: dict[str, Any] = {}
    ctrl_ns = getattr(widget, "controls", None)
    if ctrl_ns is not None:
        for attr, ctrl in vars(ctrl_ns).items():
            if attr == "widget":
                continue
            snap = _control_snapshot(ctrl)
            if snap is not None:
                named_controls[attr] = snap

    # Full visible/active Qt control tree summary
    buttons: list[dict[str, Any]] = []
    qt_controls: list[dict[str, Any]] = []
    for child in widget.findChildren((QCheckBox, QRadioButton, QComboBox, QSpinBox, QDoubleSpinBox, QSlider, QLineEdit, QPushButton)):
        snap = _control_snapshot(child)
        if snap is None:
            continue
        if child.objectName():
            snap["object_name"] = child.objectName()
        if isinstance(child, QPushButton):
            if snap.get("text"):
                buttons.append(snap)
        else:
            qt_controls.append(snap)

    graph_name = getattr(widget, "graph_name", None)
    graph_writers = [
        {
            "writer": getattr(wr, "__name__", type(wr).__name__),
            "extensions": list(getattr(wr, "EXTENSIONS", ()) or ()),
        }
        for wr in getattr(widget, "graph_writers", ()) or ()
    ]

    return {
        "node_id": nid,
        "title": node.title,
        "name": node.description.name,
        "widget_class": type(widget).__name__,
        "qualified_name": node.description.qualified_name,
        "settings": settings_values,
        "named_controls": named_controls,
        "qt_controls": qt_controls[:80],
        "buttons": buttons[:40],
        "supports_vector_graph_export": bool(graph_name),
        "graph_writers": graph_writers,
        "inputs": [{"name": c.name, "types": list(c.types)} for c in node.input_channels()],
        "outputs": [{"name": c.name, "types": list(c.types)} for c in node.output_channels()],
    }


def _set_nested_setting(widget: Any, key: str, value: Any) -> None:
    parts = key.split(".")
    target = widget
    for part in parts[:-1]:
        if not hasattr(target, part):
            raise AttributeError(f"Setting path {key!r} failed: missing attribute {part!r} on {type(widget).__name__}")
        target = getattr(target, part)
    leaf = parts[-1]
    if not hasattr(target, leaf):
        raise AttributeError(f"Setting {key!r} does not exist on {type(widget).__name__}")
    setattr(target, leaf, value)

    # Also invoke attached Qt control callback if present cleanly
    ctrl_ns = getattr(target, "controls", None)
    ctrl = getattr(ctrl_ns, leaf, None) if ctrl_ns is not None else None
    if ctrl is not None:
        cb = getattr(ctrl, "callback", None)
        if callable(cb):
            cb()


def configure_widget(
    widget: Any,
    settings: dict[str, Any] | None = None,
    python_script: str | None = None,
    button_text: str | None = None,
    trigger_commit: bool = True,
) -> dict[str, Any]:
    """Configure settings, script text, file paths, or action buttons on any live Orange widget."""
    from PyQt5.QtWidgets import QPushButton

    cls_name = type(widget).__name__
    applied_settings: dict[str, Any] = {}

    # Convenience file path handling for OWFile / OWCorpus
    if settings and any(k in settings for k in ("file_path", "path")):
        settings = dict(settings)
        fpath = str(settings.pop("file_path", None) or settings.pop("path"))
        resolved = str(Path(fpath).resolve()) if Path(fpath).exists() else fpath
        if hasattr(widget, "add_path"):
            widget.add_path(resolved)
        if hasattr(widget, "LOCAL_FILE"):
            widget.source = widget.LOCAL_FILE
        if hasattr(widget, "load_data"):
            widget.load_data()
        applied_settings["file_path"] = resolved

    if settings:
        for key, value in settings.items():
            _set_nested_setting(widget, key, value)
            applied_settings[key] = json_safe(value)

    if python_script is not None:
        if hasattr(widget, "text") and hasattr(widget.text, "setPlainText"):
            widget.text.setPlainText(python_script)
            if hasattr(widget, "commitChangesToLibrary"):
                widget.commitChangesToLibrary()
            applied_settings["python_script_chars"] = len(python_script)
        elif hasattr(widget, "scriptText"):
            widget.scriptText = python_script
            applied_settings["python_script_chars"] = len(python_script)
        else:
            raise ValueError(f"Widget {cls_name} does not expose a script editor.")

    clicked_button: str | None = None
    if button_text:
        target_low = button_text.strip().lower()
        for btn in widget.findChildren(QPushButton):
            if btn.text().strip().lower() == target_low or target_low in btn.text().strip().lower():
                if btn.isEnabled():
                    btn.click()
                    clicked_button = btn.text().strip()
                    break
        if clicked_button is None:
            available = [b.text().strip() for b in widget.findChildren(QPushButton) if b.text().strip()]
            raise ValueError(f"Enabled button {button_text!r} not found. Available: {available}")

    committed_via: list[str] = []
    if trigger_commit:
        for method_name in ("unconditional_commit", "apply", "commit", "send_data", "apply_domain_edit"):
            attr = getattr(widget, method_name, None)
            if attr is None:
                continue
            now_fn = getattr(attr, "now", None)
            if callable(now_fn):
                now_fn()
                committed_via.append(f"{method_name}.now()")
                break
            if callable(attr):
                # Avoid OWBaseLearner.apply() calling itself without data safely
                attr()
                committed_via.append(f"{method_name}()")
                break

    return {
        "widget_class": cls_name,
        "applied_settings": applied_settings,
        "clicked_button": clicked_button,
        "committed_via": committed_via,
    }


def _describe_signal_value(val: Any) -> dict[str, Any]:
    if val is None:
        return {"type": "None", "present": False}
    if hasattr(val, "domain") and hasattr(val, "__len__"):
        return {
            "type": type(val).__name__,
            "present": True,
            "row_count": len(val),
            "attribute_count": len(val.domain.attributes),
            "class_vars": [c.name for c in val.domain.class_vars],
            "metas": [m.name for m in val.domain.metas],
        }
    if hasattr(val, "shape") and hasattr(val, "row_items"):
        return {
            "type": type(val).__name__,
            "present": True,
            "shape": list(val.shape),
        }
    if hasattr(val, "actual") and hasattr(val, "predicted"):
        return {
            "type": type(val).__name__,
            "present": True,
            "row_count": len(val.actual),
            "n_methods": len(val.predicted),
        }
    if hasattr(val, "name") and type(val).__module__.startswith("Orange"):
        return {
            "type": type(val).__name__,
            "present": True,
            "name": str(val.name),
        }
    return {"type": type(val).__name__, "present": True, "repr": str(val)[:200]}


def _unwrap_lazy(sig_val: Any) -> Any:
    if hasattr(sig_val, "value"):
        try:
            return sig_val.value
        except Exception:
            return sig_val
    return sig_val


def inspect_widget_signals(scheme: Any, nid: str, node: Any, widget: Any) -> dict[str, Any]:
    """Inspect all incoming and outgoing link signals currently active on a node."""
    sm = scheme.signal_manager
    in_links: list[dict[str, Any]] = []
    out_links: list[dict[str, Any]] = []

    for link in scheme.find_links(sink_node=node):
        sigs = sm.signals_on_link(link)
        val = _unwrap_lazy(sigs[-1].value) if sigs else None
        in_links.append(
            {
                "from_node": link.source_node.title,
                "source_channel": link.source_channel.name,
                "target_channel": link.sink_channel.name,
                "enabled": bool(link.enabled),
                "signal": _describe_signal_value(val),
            }
        )

    for link in scheme.find_links(source_node=node):
        sigs = sm.signals_on_link(link)
        val = _unwrap_lazy(sigs[-1].value) if sigs else None
        out_links.append(
            {
                "to_node": link.sink_node.title,
                "source_channel": link.source_channel.name,
                "target_channel": link.sink_channel.name,
                "enabled": bool(link.enabled),
                "signal": _describe_signal_value(val),
            }
        )

    return {
        "node_id": nid,
        "title": node.title,
        "widget_class": type(widget).__name__,
        "incoming_links": in_links,
        "outgoing_links": out_links,
    }


def _find_table_on_node(scheme: Any, node: Any, widget: Any, channel: str | None, direction: str) -> Any:
    sm = scheme.signal_manager
    links = (
        scheme.find_links(source_node=node)
        if direction == "output"
        else scheme.find_links(sink_node=node)
    )
    for link in links:
        ch_name = link.source_channel.name if direction == "output" else link.sink_channel.name
        if channel and ch_name.strip().lower() != channel.strip().lower():
            continue
        sigs = sm.signals_on_link(link)
        if sigs:
            val = _unwrap_lazy(sigs[-1].value)
            if val is not None and hasattr(val, "domain"):
                return val

    # Fallback: check common widget instance attributes or Output descriptor objects
    for attr in ("data", "corpus", "out_data", "selected_data"):
        cand = getattr(widget, attr, None)
        if cand is not None and hasattr(cand, "domain"):
            return cand

    inp = getattr(widget, "input", None)
    if inp is not None and hasattr(getattr(inp, "table", None), "domain"):
        return inp.table

    if direction == "output" and hasattr(widget, "Outputs"):
        outputs_cls = getattr(type(widget), "Outputs", None)
        if outputs_cls is not None:
            for name in dir(outputs_cls):
                if name.startswith("_"):
                    continue
                out_desc = getattr(outputs_cls, name, None)
                out_name = getattr(out_desc, "name", name)
                if channel and out_name.lower() != channel.lower():
                    continue
                # Try `send` cache on signal_manager if stored on linkless output
                # Fall through cleanly
    return None


def read_widget_table(
    scheme: Any,
    nid: str,
    node: Any,
    widget: Any,
    channel: str | None = None,
    offset: int = 0,
    limit: int = 50,
    columns: list[str] | None = None,
    direction: str = "output",
) -> dict[str, Any]:
    """Read paginated tabular rows from any widget's active input or output Table/Corpus."""
    table = _find_table_on_node(scheme, node, widget, channel=channel, direction=direction)
    if table is None:
        raise RuntimeError(
            f"No active {direction} Table/Corpus found on node {nid}:{node.title}. "
            "Connect an outgoing link or load data into the widget first."
        )

    dom = table.domain
    all_vars = list(dom.class_vars) + list(dom.metas) + list(dom.attributes)
    if columns:
        wanted = {c.strip() for c in columns}
        selected_vars = [v for v in all_vars if v.name in wanted]
        if not selected_vars:
            raise ValueError(f"Requested columns {columns} not found in {[v.name for v in all_vars[:30]]}")
    else:
        selected_vars = all_vars[:40]

    total = len(table)
    start = max(0, min(offset, total))
    end = min(total, start + max(1, limit))
    rows = [
        {v.name: json_safe(table[i, v].value) for v in selected_vars}
        for i in range(start, end)
    ]

    return {
        "node_id": nid,
        "title": node.title,
        "direction": direction,
        "total_rows": total,
        "offset": start,
        "limit": limit,
        "returned_rows": len(rows),
        "columns": [v.name for v in selected_vars],
        "rows": rows,
    }


def export_widget_data(
    scheme: Any,
    nid: str,
    node: Any,
    widget: Any,
    output_path: str,
    channel: str | None = None,
) -> dict[str, Any]:
    """Export any widget's live Table/Corpus (.tab/.csv/.xlsx), DistMatrix (.dst), or Model (.pkcls)."""
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    sm = scheme.signal_manager

    target_obj = None
    for link in scheme.find_links(source_node=node):
        if channel and link.source_channel.name.lower() != channel.lower():
            continue
        sigs = sm.signals_on_link(link)
        if sigs:
            target_obj = _unwrap_lazy(sigs[-1].value)
            if target_obj is not None:
                break

    if target_obj is None:
        target_obj = _find_table_on_node(scheme, node, widget, channel=channel, direction="output")
        if target_obj is None and hasattr(widget, "model") and widget.model is not None:
            target_obj = widget.model

    if target_obj is None:
        raise RuntimeError(f"No exportable live Table, Corpus, DistMatrix, or Model found on node {nid}:{node.title}.")

    if hasattr(target_obj, "save") and hasattr(target_obj, "domain"):
        target_obj.save(str(out))
        return {
            "node_id": nid,
            "exported_kind": type(target_obj).__name__,
            "output_path": str(out),
            "row_count": len(target_obj),
        }

    if hasattr(target_obj, "save") and hasattr(target_obj, "shape"):
        target_obj.save(str(out))
        return {
            "node_id": nid,
            "exported_kind": type(target_obj).__name__,
            "output_path": str(out),
            "shape": list(target_obj.shape),
        }

    with open(out, "wb") as f:
        pickle.dump(target_obj, f)
    return {
        "node_id": nid,
        "exported_kind": type(target_obj).__name__,
        "output_path": str(out),
        "format": "pickle",
    }


def _strip_html(raw_html: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", raw_html)
    return re.sub(r"\s+", " ", html_lib.unescape(without_tags)).strip()


def get_widget_report(
    nid: str,
    node: Any,
    widget: Any,
    save_html_path: str | None = None,
) -> dict[str, Any]:
    """Invoke Orange's native ``create_report_html()`` on any widget and return HTML & plain summary."""
    widget.create_report_html()
    raw_html = getattr(widget, "report_html", "") or ""
    saved_path: str | None = None
    if save_html_path:
        out = Path(save_html_path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        full_doc = (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{html_lib.escape(node.title)}</title>"
            "<style>body{font-family:Segoe UI,Arial,sans-serif;max-width:960px;margin:24px auto;color:#222;}"
            "table{border-collapse:collapse;margin:8px 0;}th,td{border:1px solid #ccc;padding:4px 8px;}"
            "h1,h2{color:#1F3A5F;}</style></head><body>"
            f"{raw_html}</body></html>"
        )
        out.write_text(full_doc, encoding="utf-8")
        saved_path = str(out)

    return {
        "node_id": nid,
        "title": node.title,
        "widget_class": type(widget).__name__,
        "text_summary": _strip_html(raw_html),
        "report_html": raw_html,
        "saved_path": saved_path,
    }


def export_widget_plot(
    nid: str,
    node: Any,
    widget: Any,
    output_path: str,
    fmt: str = "auto",
    width: int = 1080,
    height: int = 700,
    pump_fn: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Export visualization widgets natively via Orange's ``graph_writers`` (SVG/PDF/PNG/Matplotlib) or Qt."""
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    ext = out.suffix.lower() if fmt == "auto" and out.suffix else f".{fmt.lstrip('.').lower()}"
    if not ext or ext == ".auto":
        ext = ".png"
    if not out.suffix:
        out = out.with_suffix(ext)

    widget.resize(width, height)
    widget.show()
    widget.raise_()
    if pump_fn:
        pump_fn(350)

    graph_name = getattr(widget, "graph_name", None)
    writers = list(getattr(widget, "graph_writers", ()) or ())
    graph_obj = _resolve_graph_obj(widget, graph_name) if graph_name else None

    if graph_obj is not None and writers:
        chosen_writer = None
        for writer in writers:
            writer_exts = [e.lower() for e in getattr(writer, "EXTENSIONS", ()) or ()]
            if ext in writer_exts:
                chosen_writer = writer
                break
        if chosen_writer is not None:
            chosen_writer.write(str(out), graph_obj)
            widget.hide()
            return {
                "node_id": nid,
                "title": node.title,
                "widget_class": type(widget).__name__,
                "method": f"graph_writer:{getattr(chosen_writer, '__name__', type(chosen_writer).__name__)}",
                "output_path": str(out),
                "format": ext.lstrip("."),
            }

    # Clean vector SVG/PDF Qt fallback or PNG grab
    try:
        from orangewidget.widget import MessageOverlayWidget

        for bar in widget.findChildren(MessageOverlayWidget):
            bar.hide()
        if pump_fn:
            pump_fn(50)
    except Exception:
        pass

    if ext == ".svg":
        from PyQt5.QtCore import QSize
        from PyQt5.QtGui import QPainter
        from PyQt5.QtSvg import QSvgGenerator

        gen = QSvgGenerator()
        gen.setFileName(str(out))
        gen.setSize(QSize(widget.width(), widget.height()))
        painter = QPainter(gen)
        widget.render(painter)
        painter.end()
        widget.hide()
        return {
            "node_id": nid,
            "title": node.title,
            "widget_class": type(widget).__name__,
            "method": "Qt.QSvgGenerator",
            "output_path": str(out),
            "format": "svg",
        }

    if ext == ".pdf":
        from PyQt5.QtGui import QPainter, QPdfWriter

        pdf = QPdfWriter(str(out))
        painter = QPainter(pdf)
        widget.render(painter)
        painter.end()
        widget.hide()
        return {
            "node_id": nid,
            "title": node.title,
            "widget_class": type(widget).__name__,
            "method": "Qt.QPdfWriter",
            "output_path": str(out),
            "format": "pdf",
        }

    pixmap = widget.grab()
    pixmap.save(str(out))
    widget.hide()
    return {
        "node_id": nid,
        "title": node.title,
        "widget_class": type(widget).__name__,
        "method": "Qt.grab",
        "output_path": str(out),
        "format": ext.lstrip("."),
        "width": pixmap.width(),
        "height": pixmap.height(),
    }


def extract_universal_summary(
    scheme: Any,
    nid: str,
    node: Any,
    widget: Any,
    messages: list[dict[str, str]],
    first_output_fn: Callable[[Any], Any],
    sample_rows: int = 5,
) -> dict[str, Any]:
    """Extract structured summary from specialized widgets and universal Qt/signal fallbacks."""
    cls_name = type(widget).__name__
    result: dict[str, Any] = {
        "node_id": nid,
        "title": node.title,
        "name": node.description.name,
        "widget_class": cls_name,
        "qualified_name": node.description.qualified_name,
        "messages": messages,
    }

    # 1. Corpus Viewer
    if cls_name == "OWCorpusViewer":
        corpus = getattr(widget, "corpus", None)
        result["info"] = {
            "tokens": getattr(widget, "n_tokens", None),
            "types": getattr(widget, "n_types", None),
            "matching": getattr(widget, "n_matching", None),
            "matches": getattr(widget, "n_matches", None),
            "show_tokens": bool(getattr(widget, "show_tokens", False)),
        }
        if corpus is not None:
            docs: list[dict[str, Any]] = []
            tok_list = list(corpus.ngrams_iterator(include_postags=True)) if corpus.has_tokens() else None
            display_feats = [f.name for f in getattr(widget, "display_features", ())]
            for i in range(min(sample_rows, len(corpus))):
                row_data = {fname: str(corpus[i, fname]) for fname in display_feats}
                entry: dict[str, Any] = {"index": i, "fields": row_data}
                if tok_list is not None:
                    entry["tokens"] = tok_list[i]
                docs.append(entry)
            result["sample_documents"] = docs
        return result

    # 2. Corpus
    if cls_name == "OWCorpus":
        corpus = getattr(widget, "corpus", None)
        if corpus is not None:
            result["document_count"] = len(corpus)
            result["language"] = getattr(widget, "language", None)
            result["used_text_features"] = [f.name for f in getattr(widget, "used_attrs", ())]
            result["title_variable"] = str(getattr(widget, "title_variable", ""))
            result["sample_titles"] = [str(t) for t in corpus.titles[:sample_rows]]
        return result

    # 3. Preprocess Text
    if cls_name == "OWPreprocess" and hasattr(widget, "output_info"):
        result["autocommit"] = getattr(widget, "autocommit", None)
        result["preview"] = getattr(widget, "preview", None)
        result["output_info"] = getattr(widget, "output_info", None)
        result["storedsettings"] = json_safe(getattr(widget, "storedsettings", None))
        return result

    # 4. Data Table
    if cls_name == "OWTable":
        inp = getattr(widget, "input", None)
        table = getattr(inp, "table", None) if inp is not None else None
        if table is not None:
            result.update(summarize_table(table, sample_rows=sample_rows))
        return result

    # 5. Bag of Words / File
    if cls_name == "OWTBagOfWords":
        result["parameters"] = {
            "wlocal": getattr(widget, "wlocal", None),
            "wglobal": getattr(widget, "wglobal", None),
            "normalization": getattr(widget, "normalization", None),
        }
        out_table = first_output_fn(node)
        if out_table is not None:
            result.update(summarize_table(out_table, sample_rows=sample_rows))
            return result
        table = getattr(widget, "data", None)
        if table is not None and hasattr(table, "domain"):
            result.update(summarize_table(table, sample_rows=sample_rows))
        return result

    if cls_name == "OWFile":
        table = getattr(widget, "data", None)
        if table is not None and hasattr(table, "domain"):
            result.update(summarize_table(table, sample_rows=sample_rows))
        return result

    # 6. Python Script
    if cls_name == "OWPythonScript":
        result["script_text"] = widget.text.toPlainText() if hasattr(widget, "text") else getattr(widget, "scriptText", None)
        out_data = widget.console.locals.get("out_data") if hasattr(widget, "console") else None
        if out_data is not None and hasattr(out_data, "domain"):
            result["out_data"] = summarize_table(out_data, sample_rows=sample_rows)
        return result

    # 7. Distributions
    if cls_name == "OWDistributions":
        data = getattr(widget, "data", None)
        cvar = getattr(widget, "cvar", None)
        var = getattr(widget, "var", None)
        result["variable"] = getattr(var, "name", None)
        result["split_by"] = getattr(cvar, "name", None)
        if data is not None:
            result["row_count"] = len(data)
            target_var = cvar or var
            if target_var is not None and getattr(target_var, "is_discrete", False):
                col = data.get_column(target_var)
                result["value_counts"] = {
                    label: int((col == val_idx).sum())
                    for val_idx, label in enumerate(target_var.values)
                }
        return result

    # 8. Test and Score
    if cls_name == "OWTestAndScore":
        from PyQt5.QtCore import Qt

        st = getattr(widget, "score_table", None)
        if st is not None:
            m = st.model
            headers = [m.headerData(c, Qt.Horizontal) for c in range(m.columnCount())]
            result["headers"] = headers
            result["scores"] = [
                {str(headers[c]): json_safe(m.index(r, c).data()) for c in range(m.columnCount())}
                for r in range(m.rowCount())
            ]
        return result

    # 9. Confusion Matrix
    if cls_name == "OWConfusionMatrix":
        res = getattr(widget, "results", None)
        learners = list(getattr(widget, "learners", ()))
        result["learners"] = learners
        if res is not None and getattr(widget, "data", None) is not None:
            from Orange.widgets.evaluate.owconfusionmatrix import confusion_matrix

            class_names = list(widget.data.domain.class_var.values)
            result["confusion_matrices"] = {
                lname: {
                    "classes": class_names,
                    "matrix": [[int(x) for x in row] for row in confusion_matrix(res, idx).tolist()],
                }
                for idx, lname in enumerate(learners)
            }
        return result

    # 10. Predictions
    if cls_name == "OWPredictions":
        from PyQt5.QtCore import Qt

        result["predictors"] = [p.name for p in getattr(widget, "predictors", ())]
        st = getattr(widget, "score_table", None)
        if st is not None:
            m = st.model
            headers = [m.headerData(c, Qt.Horizontal) for c in range(m.columnCount())]
            result["scores"] = [
                {str(headers[c]): json_safe(m.index(r, c).data()) for c in range(m.columnCount())}
                for r in range(m.rowCount())
            ]
        pred_out = first_output_fn(node)
        if pred_out is not None and hasattr(pred_out, "domain"):
            result["predictions_table"] = summarize_table(pred_out, sample_rows=sample_rows)
        return result

    # 11. Universal fallback across ALL other Orange widgets (KMeans, PCA, Distances, Models, Add-ons)
    out_val = first_output_fn(node)
    if out_val is not None and hasattr(out_val, "domain"):
        result["output_table"] = summarize_table(out_val, sample_rows=sample_rows)
    elif hasattr(widget, "data") and hasattr(getattr(widget, "data", None), "domain"):
        result.update(summarize_table(widget.data, sample_rows=sample_rows))

    if hasattr(widget, "model") and widget.model is not None:
        result["model_name"] = getattr(widget.model, "name", type(widget.model).__name__)
    if hasattr(widget, "pca_model") and widget.pca_model is not None:
        vr = getattr(widget.pca_model, "explained_variance_ratio_", None)
        if vr is not None:
            result["explained_variance_ratio"] = [float(x) for x in vr]

    # Try Orange's built-in report text if no structured output was captured yet
    try:
        widget.create_report_html()
        rep_txt = _strip_html(getattr(widget, "report_html", "") or "")
        if rep_txt:
            result["report_summary"] = rep_txt[:1500]
    except Exception:
        pass

    return result
