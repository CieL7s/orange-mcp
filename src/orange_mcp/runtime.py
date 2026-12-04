"""Live Orange3 + PyQt5 execution, inspection, and screenshot engine."""

from __future__ import annotations

import importlib.metadata
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

from .ows import inspect_ows


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r"[^\w\-. ]+", "_", text).strip().replace(" ", "_")
    return re.sub(r"_+", "_", cleaned).strip("_") or "widget"


class OrangeRuntime:
    """Manages the Qt application, Orange widget registry, and active workflow."""

    def __init__(self) -> None:
        self._app: Any = None
        self._registry: Any = None
        self._scheme: Any = None
        self._editor: Any = None
        self._ows_path: Path | None = None
        self._basedir: Path | None = None
        self._id_to_node: dict[str, Any] = {}
        self._node_to_id: dict[Any, str] = {}
        self._dispatcher: Any = None

    # ------------------------------------------------------------------
    # Qt lifecycle & thread marshalling
    # ------------------------------------------------------------------
    def ensure_qt(self) -> Any:
        """Initialize QApplication (with WebEngine OpenGL sharing) on the current thread."""
        if self._app is not None:
            return self._app

        from PyQt5 import QtWebEngineWidgets  # noqa: F401 - must precede QApplication
        from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal
        from PyQt5.QtWidgets import QApplication

        existing = QApplication.instance()
        if existing is None:
            QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
            app = QApplication([sys.argv[0]])
            app.setQuitOnLastWindowClosed(False)
        else:
            app = existing

        class _Dispatcher(QObject):
            invoke_signal = pyqtSignal(object)

            def __init__(self) -> None:
                super().__init__()
                self.invoke_signal.connect(self._run, Qt.QueuedConnection)

            def _run(self, payload: tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any], Future[Any]]) -> None:
                fn, args, kwargs, fut = payload
                try:
                    fut.set_result(fn(*args, **kwargs))
                except BaseException as exc:  # pragma: no cover - forwarded via Future
                    fut.set_exception(exc)

        self._app = app
        self._dispatcher = _Dispatcher()
        self._QTimer = QTimer
        return app

    def run_on_qt(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Execute `fn` on the Qt application thread and return its result."""
        app = self.ensure_qt()
        from PyQt5.QtCore import QThread

        if QThread.currentThread() == app.thread():
            return fn(*args, **kwargs)
        fut: Future[Any] = Future()
        self._dispatcher.invoke_signal.emit((fn, args, kwargs, fut))
        return fut.result()

    def quit_qt(self) -> None:
        if self._app is not None:
            from PyQt5.QtCore import QMetaObject, Qt

            QMetaObject.invokeMethod(self._app, "quit", Qt.QueuedConnection)

    def ensure_registry(self) -> Any:
        """Discover and cache installed Orange3 and add-on widget descriptions."""
        if self._registry is not None:
            return self._registry

        self.ensure_qt()
        from Orange.canvas import config as orange_config
        from orangecanvas import config as oc_config
        from orangecanvas.registry import WidgetRegistry, cache, set_global_registry
        from orangecanvas.registry.qt import QtRegistryHandler

        cfg = orange_config.Config()
        oc_config.set_default(cfg)
        cfg.init()

        reg = WidgetRegistry()
        handler = QtRegistryHandler(registry=reg)
        wd = cfg.widget_discovery(handler, cached_descriptions=cache.registry_cache())
        wd.run(cfg.widgets_entry_points())
        cache.save_registry_cache(wd.cached_descriptions)
        set_global_registry(reg)
        self._registry = reg
        return reg

    # ------------------------------------------------------------------
    # Event loop helpers
    # ------------------------------------------------------------------
    def _pump_event_loop(self, duration_ms: int) -> None:
        from PyQt5.QtCore import QEventLoop, QTimer

        loop = QEventLoop()
        QTimer.singleShot(max(1, duration_ms), loop.quit)
        loop.exec_()

    def _wait_until_idle(self, timeout_sec: float = 90.0, quiet_sec: float = 0.8) -> bool:
        if self._scheme is None:
            return True

        from PyQt5.QtCore import QEventLoop, QTimer

        sm = self._scheme.signal_manager
        deadline = time.monotonic() + timeout_sec
        quiet_since: float | None = None

        while time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(25, loop.quit)
            loop.exec_()

            busy = False
            for node in self._scheme.nodes:
                if sm.is_pending(node):
                    busy = True
                    break
                widget = self._scheme.widget_for_node(node)
                if widget is not None and (widget.isBlocking() or widget.processingState):
                    busy = True
                    break

            if not busy:
                if quiet_since is None:
                    quiet_since = time.monotonic()
                elif time.monotonic() - quiet_since >= quiet_sec:
                    return True
            else:
                quiet_since = None

        return False

    # ------------------------------------------------------------------
    # Public runtime operations
    # ------------------------------------------------------------------
    def environment_info(self) -> dict[str, Any]:
        """Return installed Python, Orange3, Qt, and add-on package versions."""
        pkgs = [
            "Orange3",
            "Orange3-Text",
            "orange-canvas-core",
            "orange-widget-base",
            "PyQt5",
            "PyQtWebEngine",
            "PySastrawi",
            "mcp",
            "scikit-learn",
            "pandas",
        ]
        versions: dict[str, str | None] = {}
        for name in pkgs:
            try:
                versions[name] = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                versions[name] = None

        info: dict[str, Any] = {
            "python_version": sys.version.split()[0],
            "platform": sys.platform,
            "packages": versions,
            "registry_initialized": self._registry is not None,
            "active_workflow": str(self._ows_path) if self._ows_path else None,
        }
        if self._registry is not None:
            info["registered_widget_count"] = len(self._registry.widgets())
        return info

    def open_workflow(
        self,
        ows_path: str | Path,
        basedir: str | Path | None = None,
        wait_timeout: float = 90.0,
        auto_commit_manual_nodes: bool = True,
    ) -> dict[str, Any]:
        """Load an `.ows` workflow, instantiate its widgets, and wait for signal propagation."""
        path = Path(ows_path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Workflow file not found: {path}")

        self.close_workflow()
        reg = self.ensure_registry()

        from orangecanvas.scheme.readwrite import scheme_load
        from orangewidget.workflow.widgetsscheme import WidgetsScheme

        tree = ET.parse(path)
        xml_node_ids = [el.attrib.get("id", str(i)) for i, el in enumerate(tree.findall("./nodes/node"))]

        scheme = WidgetsScheme()
        base = Path(basedir).resolve() if basedir else path.parent
        scheme.set_runtime_env("basedir", str(base))

        with open(path, "rb") as f:
            scheme_load(scheme, f, registry=reg)

        self._scheme = scheme
        self._ows_path = path
        self._basedir = base
        self._id_to_node = {}
        self._node_to_id = {}

        for idx, node in enumerate(scheme.nodes):
            nid = xml_node_ids[idx] if idx < len(xml_node_ids) else str(idx)
            self._id_to_node[nid] = node
            self._node_to_id[node] = nid
            scheme.widget_for_node(node)

        settled = self._wait_until_idle(timeout_sec=wait_timeout)

        # Trigger nodes with autocommit=False if requested so downstream nodes receive data
        triggered_manual: list[str] = []
        if auto_commit_manual_nodes:
            for nid, node in self._id_to_node.items():
                widget = scheme.widget_for_node(node)
                if widget is None:
                    continue
                if getattr(widget, "autocommit", True) is False and hasattr(widget, "apply"):
                    if getattr(widget, "data", None) is not None:
                        widget.apply()
                        triggered_manual.append(f"{nid}:{node.title}")
            if triggered_manual:
                settled = self._wait_until_idle(timeout_sec=wait_timeout)

        return {
            "workflow_path": str(path),
            "basedir": str(base),
            "node_count": len(scheme.nodes),
            "link_count": len(scheme.links),
            "settled": settled,
            "triggered_manual_nodes": triggered_manual,
            "widgets": self.list_widgets()["widgets"],
        }

    def close_workflow(self) -> dict[str, Any]:
        """Close the active workflow, editor, and all widget windows."""
        had_workflow = self._scheme is not None
        if self._editor is not None:
            try:
                self._editor.hide()
                self._editor.close()
                self._editor.deleteLater()
            except Exception:
                pass
            self._editor = None

        if self._scheme is not None:
            for node in list(self._scheme.nodes):
                try:
                    w = self._scheme.widget_for_node(node)
                    if w is not None:
                        w.hide()
                        w.close()
                except Exception:
                    pass
            try:
                self._scheme.clear()
            except Exception:
                pass
            self._scheme = None

        self._ows_path = None
        self._basedir = None
        self._id_to_node = {}
        self._node_to_id = {}
        return {"closed": had_workflow}

    def _require_scheme(self) -> Any:
        if self._scheme is None:
            raise RuntimeError("No active workflow loaded. Call orange_open_workflow first.")
        return self._scheme

    def _resolve_node(self, node_id_or_title: str) -> tuple[str, Any]:
        self._require_scheme()
        key = node_id_or_title.strip()
        if key in self._id_to_node:
            return key, self._id_to_node[key]

        lower = key.lower()
        exact_title = [(nid, n) for nid, n in self._id_to_node.items() if n.title.strip().lower() == lower]
        if len(exact_title) == 1:
            return exact_title[0]
        if len(exact_title) > 1:
            ids = ", ".join(nid for nid, _ in exact_title)
            raise ValueError(f"Multiple nodes match title {node_id_or_title!r}; use node_id instead ({ids}).")

        exact_name = [(nid, n) for nid, n in self._id_to_node.items() if n.description.name.strip().lower() == lower]
        if len(exact_name) == 1:
            return exact_name[0]
        if len(exact_name) > 1:
            ids = ", ".join(nid for nid, _ in exact_name)
            raise ValueError(f"Multiple nodes match name {node_id_or_title!r}; use node_id instead ({ids}).")

        available = [f"{nid}:{n.title}" for nid, n in self._id_to_node.items()]
        raise ValueError(f"Node {node_id_or_title!r} not found. Available: {available}")

    def _widget_messages(self, widget: Any) -> list[dict[str, str]]:
        msgs: list[dict[str, str]] = []
        for group in getattr(widget, "message_groups", ()):
            sev = getattr(group, "severity", 0)
            sev_name = {1: "info", 2: "warning", 3: "error"}.get(int(sev), str(sev))
            for msg in getattr(group, "active", ()):
                msgs.append({"severity": sev_name, "text": msg.formatted})
        return msgs

    def list_widgets(self) -> dict[str, Any]:
        """List all nodes and their execution/message status in the active workflow."""
        scheme = self._require_scheme()
        items: list[dict[str, Any]] = []
        for nid, node in self._id_to_node.items():
            w = scheme.widget_for_node(node)
            items.append(
                {
                    "node_id": nid,
                    "title": node.title,
                    "name": node.description.name,
                    "qualified_name": node.description.qualified_name,
                    "is_blocking": bool(w.isBlocking()) if w else False,
                    "processing_state": int(w.processingState) if w else 0,
                    "messages": self._widget_messages(w) if w else [],
                }
            )
        return {"workflow_path": str(self._ows_path), "widgets": items}

    # ------------------------------------------------------------------
    # Structured widget data extraction
    # ------------------------------------------------------------------
    def get_widget_summary(self, node_id_or_title: str, sample_rows: int = 5) -> dict[str, Any]:
        """Extract structured metrics, tables, or document previews from a widget."""
        scheme = self._require_scheme()
        nid, node = self._resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        qname = node.description.qualified_name
        cls_name = type(w).__name__

        result: dict[str, Any] = {
            "node_id": nid,
            "title": node.title,
            "name": node.description.name,
            "widget_class": cls_name,
            "qualified_name": qname,
            "messages": self._widget_messages(w),
        }

        # 1. Corpus Viewer
        if cls_name == "OWCorpusViewer":
            corpus = getattr(w, "corpus", None)
            result["info"] = {
                "tokens": getattr(w, "n_tokens", None),
                "types": getattr(w, "n_types", None),
                "matching": getattr(w, "n_matching", None),
                "matches": getattr(w, "n_matches", None),
                "show_tokens": bool(getattr(w, "show_tokens", False)),
            }
            if corpus is not None:
                docs: list[dict[str, Any]] = []
                tok_list = list(corpus.ngrams_iterator(include_postags=True)) if corpus.has_tokens() else None
                display_feats = [f.name for f in getattr(w, "display_features", ())]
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
            corpus = getattr(w, "corpus", None)
            if corpus is not None:
                result["document_count"] = len(corpus)
                result["language"] = getattr(w, "language", None)
                result["used_text_features"] = [f.name for f in getattr(w, "used_attrs", ())]
                result["title_variable"] = str(getattr(w, "title_variable", ""))
                result["sample_titles"] = [str(t) for t in corpus.titles[:sample_rows]]
            return result

        # 3. Preprocess Text (Orange3-Text or Orange3)
        if cls_name == "OWPreprocess":
            result["autocommit"] = getattr(w, "autocommit", None)
            result["preview"] = getattr(w, "preview", None)
            result["output_info"] = getattr(w, "output_info", None)
            result["storedsettings"] = self._json_safe(getattr(w, "storedsettings", None))
            return result

        # 4. Data Table
        if cls_name == "OWTable":
            inp = getattr(w, "input", None)
            table = getattr(inp, "table", None) if inp is not None else None
            if table is not None:
                result.update(self._summarize_table(table, sample_rows=sample_rows))
            return result

        # 5. Bag of Words / File
        if cls_name == "OWTBagOfWords":
            result["parameters"] = {
                "wlocal": getattr(w, "wlocal", None),
                "wglobal": getattr(w, "wglobal", None),
                "normalization": getattr(w, "normalization", None),
            }
            out_table = self._get_first_output_value(node)
            if out_table is not None:
                result.update(self._summarize_table(out_table, sample_rows=sample_rows))
                return result
            table = getattr(w, "data", None)
            if table is not None and hasattr(table, "domain"):
                result.update(self._summarize_table(table, sample_rows=sample_rows))
            return result

        if cls_name == "OWFile":
            table = getattr(w, "data", None)
            if table is not None and hasattr(table, "domain"):
                result.update(self._summarize_table(table, sample_rows=sample_rows))
            return result

        # 6. Python Script
        if cls_name == "OWPythonScript":
            result["script_text"] = w.text.toPlainText() if hasattr(w, "text") else getattr(w, "scriptText", None)
            out_data = w.console.locals.get("out_data") if hasattr(w, "console") else None
            if out_data is not None and hasattr(out_data, "domain"):
                result["out_data"] = self._summarize_table(out_data, sample_rows=sample_rows)
            return result

        # 7. Distributions
        if cls_name == "OWDistributions":
            data = getattr(w, "data", None)
            cvar = getattr(w, "cvar", None)
            var = getattr(w, "var", None)
            result["variable"] = getattr(var, "name", None)
            result["split_by"] = getattr(cvar, "name", None)
            if data is not None:
                result["row_count"] = len(data)
                target_var = cvar or var
                if target_var is not None and getattr(target_var, "is_discrete", False):
                    col = data.get_column(target_var)
                    counts: dict[str, int] = {}
                    for val_idx, label in enumerate(target_var.values):
                        counts[label] = int((col == val_idx).sum())
                    result["value_counts"] = counts
            return result

        # 8. Test and Score
        if cls_name == "OWTestAndScore":
            from PyQt5.QtCore import Qt

            st = getattr(w, "score_table", None)
            if st is not None:
                m = st.model
                headers = [m.headerData(c, Qt.Horizontal) for c in range(m.columnCount())]
                rows = [
                    {str(headers[c]): self._json_safe(m.index(r, c).data()) for c in range(m.columnCount())}
                    for r in range(m.rowCount())
                ]
                result["headers"] = headers
                result["scores"] = rows
            return result

        # 9. Confusion Matrix
        if cls_name == "OWConfusionMatrix":
            res = getattr(w, "results", None)
            learners = list(getattr(w, "learners", ()))
            result["learners"] = learners
            if res is not None and getattr(w, "data", None) is not None:
                from Orange.widgets.evaluate.owconfusionmatrix import confusion_matrix

                class_names = list(w.data.domain.class_var.values)
                matrices: dict[str, Any] = {}
                for idx, lname in enumerate(learners):
                    cm = confusion_matrix(res, idx)
                    matrices[lname] = {
                        "classes": class_names,
                        "matrix": [[int(x) for x in row] for row in cm.tolist()],
                    }
                result["confusion_matrices"] = matrices
            return result

        # 10. Predictions
        if cls_name == "OWPredictions":
            from PyQt5.QtCore import Qt

            result["predictors"] = [p.name for p in getattr(w, "predictors", ())]
            st = getattr(w, "score_table", None)
            if st is not None:
                m = st.model
                headers = [m.headerData(c, Qt.Horizontal) for c in range(m.columnCount())]
                result["scores"] = [
                    {str(headers[c]): self._json_safe(m.index(r, c).data()) for c in range(m.columnCount())}
                    for r in range(m.rowCount())
                ]
            pred_out = self._get_first_output_value(node)
            if pred_out is not None and hasattr(pred_out, "domain"):
                result["predictions_table"] = self._summarize_table(pred_out, sample_rows=sample_rows)
            return result

        # Generic fallback
        out_val = self._get_first_output_value(node)
        if out_val is not None and hasattr(out_val, "domain"):
            result["output_table"] = self._summarize_table(out_val, sample_rows=sample_rows)
        elif hasattr(w, "data") and hasattr(getattr(w, "data", None), "domain"):
            result.update(self._summarize_table(w.data, sample_rows=sample_rows))
        return result

    def _get_first_output_value(self, node: Any) -> Any:
        sm = self._scheme.signal_manager
        for ch in node.output_channels():
            for link in self._scheme.find_links(source_node=node, source_channel=ch):
                sigs = sm.signals_on_link(link)
                if sigs:
                    val = sigs[-1].value
                    if hasattr(val, "value"):
                        try:
                            return val.value
                        except Exception:
                            pass
                    return val
        return None

    def _summarize_table(self, table: Any, sample_rows: int = 5) -> dict[str, Any]:
        dom = table.domain
        attrs = [a.name for a in dom.attributes]
        metas = [m.name for m in dom.metas]
        class_vars = [c.name for c in dom.class_vars]
        rows_preview: list[dict[str, Any]] = []
        preview_cols = list(dom.class_vars) + list(dom.metas[:4]) + list(dom.attributes[:6])
        for i in range(min(sample_rows, len(table))):
            rows_preview.append({v.name: self._json_safe(table[i, v].value) for v in preview_cols})
        return {
            "row_count": len(table),
            "attribute_count": len(attrs),
            "attributes_sample": attrs[:40],
            "class_vars": class_vars,
            "metas": metas,
            "sample_rows": rows_preview,
        }

    @classmethod
    def _json_safe(cls, val: Any) -> Any:
        if val is None or isinstance(val, (str, int, float, bool)):
            return val
        if isinstance(val, dict):
            return {str(k): cls._json_safe(v) for k, v in val.items()}
        if isinstance(val, (list, tuple, set)):
            return [cls._json_safe(v) for v in val]
        if hasattr(val, "abspath"):
            return str(val.abspath)
        if hasattr(val, "item"):
            return val.item()
        return str(val)

    # ------------------------------------------------------------------
    # Screenshot rendering & capture
    # ------------------------------------------------------------------
    def _ensure_editor(self) -> Any:
        scheme = self._require_scheme()
        if self._editor is None:
            from orangecanvas.document.schemeedit import SchemeEditWidget

            editor = SchemeEditWidget()
            editor.setRegistry(self._registry)
            editor.setScheme(scheme)
            self._editor = editor
        return self._editor

    def capture_canvas(
        self,
        output_path: str | Path,
        scale: float = 2.0,
        clear_selection: bool = True,
    ) -> dict[str, Any]:
        """Render the full Orange workflow canvas scene to a crisp high-DPI PNG."""
        from PyQt5.QtCore import QRectF
        from PyQt5.QtGui import QColor, QImage, QPainter

        editor = self._ensure_editor()
        editor.resize(1400, 900)
        editor.show()
        self._pump_event_loop(250)

        scene = editor.scene()
        if clear_selection:
            scene.clearSelection()
            self._pump_event_loop(60)

        rect = scene.itemsBoundingRect().adjusted(-40, -40, 40, 40)
        w_px = max(1, int(rect.width() * scale))
        h_px = max(1, int(rect.height() * scale))

        img = QImage(w_px, h_px, QImage.Format_ARGB32)
        img.fill(QColor("white"))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        scene.render(painter, QRectF(img.rect()), rect)
        painter.end()

        out = Path(output_path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(out))
        editor.hide()

        return {
            "output_path": str(out),
            "width": w_px,
            "height": h_px,
        }

    def capture_widget(
        self,
        node_id_or_title: str,
        output_path: str | Path,
        width: int = 1080,
        height: int = 700,
        dismiss_advice: bool = True,
        doc_index: int | None = None,
        learner_index: int | None = None,
        wait_ms: int = 400,
    ) -> dict[str, Any]:
        """Show an Orange widget cleanly, wait for Qt/WebEngine paint, and save its PNG."""
        scheme = self._require_scheme()
        nid, node = self._resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        cls_name = type(w).__name__

        w.resize(width, height)
        w.show()
        w.raise_()

        if cls_name == "OWCorpusViewer":
            if doc_index is not None and getattr(w, "corpus", None) is not None:
                from PyQt5.QtCore import QItemSelection, QItemSelectionModel

                model = w.doc_list.model()
                if 0 <= doc_index < model.rowCount():
                    idx = model.index(doc_index, 0)
                    w.doc_list.selectionModel().select(
                        QItemSelection(idx, idx), QItemSelectionModel.ClearAndSelect
                    )
                    w.selection_changed()

            if hasattr(w, "splitter"):
                w.splitter.setSizes([int(width * 0.25), int(width * 0.55)])

            self._wait_corpus_viewer_render(w, timeout_ms=max(2500, wait_ms + 1500))
        else:
            if cls_name == "OWConfusionMatrix" and learner_index is not None:
                learners = getattr(w, "learners", ())
                if 0 <= learner_index < len(learners):
                    w.selected_learner[:] = [learner_index]
                    w._learner_changed()
            self._pump_event_loop(wait_ms)

        if dismiss_advice:
            from orangewidget.widget import MessageOverlayWidget

            for bar in w.findChildren(MessageOverlayWidget):
                bar.hide()
            self._pump_event_loop(60)

        out = Path(output_path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        pixmap = w.grab()
        pixmap.save(str(out))
        w.hide()

        return {
            "node_id": nid,
            "title": node.title,
            "widget_class": cls_name,
            "output_path": str(out),
            "width": pixmap.width(),
            "height": pixmap.height(),
        }

    def _wait_corpus_viewer_render(self, widget: Any, timeout_ms: int = 3000) -> None:
        from PyQt5.QtCore import QEventLoop, QTimer

        wv = getattr(widget, "doc_webview", None)
        if wv is None:
            self._pump_event_loop(300)
            return

        done = {"ok": False}

        def _on_loaded(_ok: bool) -> None:
            done["ok"] = True

        wv.loadFinished.connect(_on_loaded)
        try:
            widget.show_docs()
            loop = QEventLoop()
            QTimer.singleShot(timeout_ms, loop.quit)
            wv.loadFinished.connect(lambda _: QTimer.singleShot(250, loop.quit))
            loop.exec_()
            self._pump_event_loop(150)
        finally:
            try:
                wv.loadFinished.disconnect(_on_loaded)
            except Exception:
                pass

    def capture_all_widgets(
        self,
        output_dir: str | Path,
        include_canvas: bool = True,
        node_ids: list[str] | None = None,
        width: int = 1080,
        height: int = 700,
    ) -> dict[str, Any]:
        """Batch capture the workflow canvas and selected (or all) widgets into `output_dir`."""
        self._require_scheme()
        out_dir = Path(output_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

        captured: list[dict[str, Any]] = []
        seq = 0
        if include_canvas:
            canvas_path = out_dir / f"{seq:02d}_Workflow_Canvas.png"
            captured.append({"kind": "canvas", **self.capture_canvas(canvas_path)})
            seq += 1

        target_ids = node_ids if node_ids is not None else list(self._id_to_node.keys())
        for nid in target_ids:
            resolved_id, node = self._resolve_node(nid)
            fname = f"{seq:02d}_{_safe_filename(node.title)}_{resolved_id}.png"
            res = self.capture_widget(resolved_id, out_dir / fname, width=width, height=height)
            captured.append({"kind": "widget", **res})
            seq += 1

        return {
            "output_dir": str(out_dir),
            "count": len(captured),
            "files": captured,
        }
