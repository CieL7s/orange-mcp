"""Shared live Qt workflow session supporting both embedded WidgetsScheme and desktop MainWindow."""

from __future__ import annotations

import base64
import html as html_lib
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from ._helpers import safe_filename
from .catalog import resolve_widget_description
from .widget_introspect import (
    configure_widget as _configure_widget,
    export_widget_data as _export_widget_data,
    export_widget_plot as _export_widget_plot,
    extract_universal_summary,
    get_widget_report as _get_widget_report,
    inspect_widget_controls as _inspect_widget_controls,
    inspect_widget_signals as _inspect_widget_signals,
    read_widget_table as _read_widget_table,
)


class SchemeSession:
    """Operates on either a standalone ``WidgetsScheme`` or a live desktop ``CanvasMainWindow``."""

    def __init__(
        self,
        get_registry: Callable[[], Any],
        main_window: Any | None = None,
    ) -> None:
        self._get_registry = get_registry
        self._main_window = main_window
        self._scheme: Any = None
        self._editor: Any = None
        self._ows_path: Path | None = None
        self._basedir: Path | None = None
        self._id_to_node: dict[str, Any] = {}
        self._node_to_id: dict[Any, str] = {}

    # ------------------------------------------------------------------
    # Active scheme & dynamic node-ID sync (handles manual mouse edits!)
    # ------------------------------------------------------------------
    def active_window(self) -> Any:
        if self._main_window is None:
            return None
        try:
            from orangecanvas.application.windowmanager import WindowListManager

            wins = WindowListManager.instance().windows()
            if self._main_window in wins:
                return self._main_window
            if wins:
                self._main_window = wins[0]
        except Exception:
            pass
        return self._main_window

    def current_document(self) -> Any:
        win = self.active_window()
        if win is not None:
            return win.current_document()
        return self._editor

    def current_scheme(self) -> Any:
        win = self.active_window()
        if win is not None:
            doc = win.current_document()
            if doc is not None:
                return doc.scheme()
        return self._scheme

    def require_scheme(self) -> Any:
        scheme = self.current_scheme()
        if scheme is None:
            raise RuntimeError(
                "No active workflow loaded. Call orange_open_workflow or orange_create_workflow first."
            )
        self._sync_node_map(scheme)
        return scheme

    def sync(self) -> dict[str, Any]:
        scheme = self.current_scheme()
        if scheme is None:
            return {"node_count": 0, "link_count": 0, "workflow_path": None}
        self._sync_node_map(scheme)
        return {
            "node_count": len(scheme.nodes),
            "link_count": len(scheme.links),
            "workflow_path": str(self.workflow_path()) if self.workflow_path() else None,
        }

    def workflow_path(self) -> Path | None:
        win = self.active_window()
        if win is not None:
            doc = win.current_document()
            p = doc.path() if doc else ""
            if p:
                return Path(p)
        return self._ows_path

    def _sync_node_map(self, scheme: Any, preferred_ids: list[str] | None = None) -> None:
        live_nodes = list(scheme.nodes)
        live_set = set(live_nodes)

        # Drop nodes removed manually via mouse/keyboard on desktop canvas
        for nid, node in list(self._id_to_node.items()):
            if node not in live_set:
                self._id_to_node.pop(nid, None)
                self._node_to_id.pop(node, None)

        # Assign stable IDs to newly created or loaded nodes
        for idx, node in enumerate(live_nodes):
            if node in self._node_to_id:
                continue
            nid = preferred_ids[idx] if preferred_ids and idx < len(preferred_ids) else self._next_node_id()
            while nid in self._id_to_node:
                nid = self._next_node_id()
            self._id_to_node[nid] = node
            self._node_to_id[node] = nid

    def _next_node_id(self) -> str:
        numeric_ids = [int(k) for k in self._id_to_node if k.isdigit()]
        next_num = (max(numeric_ids) + 1) if numeric_ids else 0
        while str(next_num) in self._id_to_node:
            next_num += 1
        return str(next_num)

    # ------------------------------------------------------------------
    # Event loop & signal waiting
    # ------------------------------------------------------------------
    def pump_event_loop(self, duration_ms: int) -> None:
        from PyQt5.QtCore import QEventLoop, QTimer

        loop = QEventLoop()
        QTimer.singleShot(max(1, duration_ms), loop.quit)
        loop.exec_()

    def wait_until_idle(self, timeout_sec: float = 90.0, quiet_sec: float = 0.8) -> bool:
        scheme = self.current_scheme()
        if scheme is None:
            return True

        from PyQt5.QtCore import QEventLoop, QTimer

        sm = scheme.signal_manager
        deadline = time.monotonic() + timeout_sec
        quiet_since: float | None = None

        while time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(25, loop.quit)
            loop.exec_()

            busy = False
            for node in scheme.nodes:
                if sm.is_pending(node):
                    busy = True
                    break
                widget = scheme.widget_for_node(node)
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
    # Workflow lifecycle (embedded or attached to desktop MainWindow)
    # ------------------------------------------------------------------
    def create_workflow(
        self,
        title: str = "",
        description: str = "",
        basedir: str | Path | None = None,
    ) -> dict[str, Any]:
        from orangewidget.workflow.widgetsscheme import WidgetsScheme

        self.close_workflow(keep_empty_in_window=False)
        self._get_registry()

        scheme = WidgetsScheme(title=title, description=description)
        base = Path(basedir).resolve() if basedir else Path.cwd().resolve()
        scheme.set_runtime_env("basedir", str(base))

        win = self.active_window()
        if win is not None:
            win.set_scheme(scheme)
            doc = win.current_document()
            doc.setPath("")
            doc.setModified(False)
            self._scheme = scheme
        else:
            self._scheme = scheme

        self._basedir = base
        self._ows_path = None
        self._id_to_node = {}
        self._node_to_id = {}
        return {
            "created": True,
            "title": title,
            "description": description,
            "basedir": str(base),
            "desktop_window": win is not None,
        }

    def open_workflow(
        self,
        ows_path: str | Path,
        basedir: str | Path | None = None,
        wait_timeout: float = 90.0,
        auto_commit_manual_nodes: bool = True,
    ) -> dict[str, Any]:
        path = Path(ows_path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Workflow file not found: {path}")

        self.close_workflow(keep_empty_in_window=False)
        reg = self._get_registry()

        from orangecanvas.scheme.readwrite import scheme_load
        from orangewidget.workflow.widgetsscheme import WidgetsScheme

        tree = ET.parse(path)
        xml_node_ids = [el.attrib.get("id", str(i)) for i, el in enumerate(tree.findall("./nodes/node"))]

        scheme = WidgetsScheme()
        base = Path(basedir).resolve() if basedir else path.parent
        scheme.set_runtime_env("basedir", str(base))

        with open(path, "rb") as f:
            scheme_load(scheme, f, registry=reg)

        win = self.active_window()
        if win is not None:
            win.set_scheme(scheme)
            doc = win.current_document()
            doc.setPath(str(path))
            doc.setModified(False)
            try:
                win.add_recent_scheme(scheme.title, str(path))
            except Exception:
                pass
        self._scheme = scheme
        self._ows_path = path
        self._basedir = base
        self._id_to_node = {}
        self._node_to_id = {}
        self._sync_node_map(scheme, preferred_ids=xml_node_ids)

        for node in scheme.nodes:
            scheme.widget_for_node(node)

        settled = self.wait_until_idle(timeout_sec=wait_timeout)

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
                settled = self.wait_until_idle(timeout_sec=wait_timeout)

        return {
            "workflow_path": str(path),
            "basedir": str(base),
            "node_count": len(scheme.nodes),
            "link_count": len(scheme.links),
            "settled": settled,
            "triggered_manual_nodes": triggered_manual,
            "desktop_window": win is not None,
            "widgets": self.list_widgets()["widgets"],
        }

    def save_workflow(self, output_path: str | Path, pretty: bool = True) -> dict[str, Any]:
        scheme = self.require_scheme()
        from orangecanvas.scheme.readwrite import scheme_to_ows_stream

        out = Path(output_path).resolve()
        if out.suffix.lower() != ".ows":
            out = out.with_suffix(".ows")
        out.parent.mkdir(parents=True, exist_ok=True)

        scheme.sync_node_properties()
        with open(out, "wb") as f:
            scheme_to_ows_stream(scheme, f, pretty=pretty, pickle_fallback=True)

        win = self.active_window()
        if win is not None:
            doc = win.current_document()
            doc.setPath(str(out))
            doc.setModified(False)
            try:
                win.add_recent_scheme(scheme.title, str(out))
            except Exception:
                pass

        self._ows_path = out
        return {
            "output_path": str(out),
            "size_bytes": out.stat().st_size,
            "node_count": len(scheme.nodes),
            "link_count": len(scheme.links),
        }

    def close_workflow(self, keep_empty_in_window: bool = True) -> dict[str, Any]:
        win = self.active_window()
        scheme = self.current_scheme()
        had_workflow = scheme is not None and (win is None or len(scheme.nodes) > 0 or bool(self.workflow_path()))

        if win is not None:
            if keep_empty_in_window:
                from orangewidget.workflow.widgetsscheme import WidgetsScheme

                blank = WidgetsScheme()
                win.set_scheme(blank)
                doc = win.current_document()
                doc.setPath("")
                doc.setModified(False)
                self._scheme = blank
        else:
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

    # ------------------------------------------------------------------
    # Studio mutations (integrates with MainWindow UndoStack when open!)
    # ------------------------------------------------------------------
    def _auto_position(self, scheme: Any) -> tuple[float, float]:
        idx = len(scheme.nodes)
        col = idx % 5
        row = idx // 5
        return (150.0 + col * 220.0, 140.0 + row * 150.0)

    def add_node(
        self,
        widget_name_or_qname: str,
        title: str | None = None,
        position: list[float] | tuple[float, float] | None = None,
        settings: dict[str, Any] | None = None,
        python_script: str | None = None,
        wait_timeout: float = 45.0,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        reg = self._get_registry()

        from orangecanvas.scheme import SchemeNode

        desc = resolve_widget_description(reg, widget_name_or_qname)
        pos = (float(position[0]), float(position[1])) if position else self._auto_position(scheme)
        node = SchemeNode(desc, title=title or desc.name, position=pos)

        doc = self.current_document()
        win = self.active_window()
        if win is not None and doc is not None:
            doc.addNode(node)
        else:
            scheme.add_node(node)

        self._sync_node_map(scheme)
        nid = self._node_to_id[node]

        widget = scheme.widget_for_node(node)
        config_info = None
        if settings or python_script is not None:
            config_info = _configure_widget(
                widget,
                settings=settings,
                python_script=python_script,
                trigger_commit=True,
            )

        settled = self.wait_until_idle(timeout_sec=wait_timeout)
        return {
            "node_id": nid,
            "title": node.title,
            "name": desc.name,
            "qualified_name": desc.qualified_name,
            "position": list(node.position),
            "settled": settled,
            "configuration": config_info,
            "messages": self.widget_messages(widget),
        }

    def remove_node(self, node_id_or_title: str) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        title = node.title
        doc = self.current_document()
        win = self.active_window()
        if win is not None and doc is not None:
            doc.removeNode(node)
        else:
            scheme.remove_node(node)
        self._sync_node_map(scheme)
        self.wait_until_idle(timeout_sec=10.0, quiet_sec=0.2)
        return {"removed_node_id": nid, "title": title}

    def connect_nodes(
        self,
        source_node: str,
        target_node: str,
        source_channel: str | None = None,
        target_channel: str | None = None,
        wait_timeout: float = 60.0,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        from orangecanvas.scheme.link import SchemeLink, compatible_channels, possible_links

        src_id, src = self.resolve_node(source_node)
        dst_id, dst = self.resolve_node(target_node)

        pairs = possible_links(src, dst)
        if not pairs:
            src_outs = [(c.name, list(c.types)) for c in src.output_channels()]
            dst_ins = [(c.name, list(c.types)) for c in dst.input_channels()]
            raise ValueError(
                f"No compatible channels between {src.title!r} outputs {src_outs} and {dst.title!r} inputs {dst_ins}."
            )

        chosen_src = None
        chosen_dst = None
        if source_channel or target_channel:
            for s_ch, d_ch in pairs:
                if source_channel and s_ch.name.strip().lower() != source_channel.strip().lower():
                    continue
                if target_channel and d_ch.name.strip().lower() != target_channel.strip().lower():
                    continue
                chosen_src, chosen_dst = s_ch, d_ch
                break
            if chosen_src is None:
                avail = [(s.name, d.name) for s, d in pairs]
                raise ValueError(
                    f"Channel pair ({source_channel!r} -> {target_channel!r}) not compatible. Valid pairs: {avail}"
                )
        else:
            for s_ch, d_ch in pairs:
                if getattr(s_ch, "default", False) or getattr(d_ch, "default", False):
                    chosen_src, chosen_dst = s_ch, d_ch
                    break
            if chosen_src is None:
                chosen_src, chosen_dst = pairs[0]

        if not compatible_channels(chosen_src, chosen_dst):
            raise ValueError(f"Incompatible channel pair: {chosen_src.name} -> {chosen_dst.name}")

        link = SchemeLink(src, chosen_src, dst, chosen_dst)
        doc = self.current_document()
        win = self.active_window()
        if win is not None and doc is not None:
            doc.addLink(link)
        else:
            scheme.add_link(link)

        settled = self.wait_until_idle(timeout_sec=wait_timeout)
        dst_widget = scheme.widget_for_node(dst)
        return {
            "source": {"node_id": src_id, "title": src.title, "channel": chosen_src.name},
            "target": {"node_id": dst_id, "title": dst.title, "channel": chosen_dst.name},
            "enabled": bool(link.enabled),
            "settled": settled,
            "target_messages": self.widget_messages(dst_widget) if dst_widget else [],
        }

    def disconnect_nodes(
        self,
        source_node: str,
        target_node: str,
        source_channel: str | None = None,
        target_channel: str | None = None,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        src_id, src = self.resolve_node(source_node)
        dst_id, dst = self.resolve_node(target_node)

        doc = self.current_document()
        win = self.active_window()
        removed = 0
        for link in list(scheme.find_links(source_node=src, sink_node=dst)):
            if source_channel and link.source_channel.name.lower() != source_channel.lower():
                continue
            if target_channel and link.sink_channel.name.lower() != target_channel.lower():
                continue
            if win is not None and doc is not None:
                doc.removeLink(link)
            else:
                scheme.remove_link(link)
            removed += 1

        self.wait_until_idle(timeout_sec=15.0, quiet_sec=0.3)
        return {
            "source_node_id": src_id,
            "target_node_id": dst_id,
            "removed_links": removed,
        }

    # ------------------------------------------------------------------
    # Node inspection, configuration, signals, reports & capture
    # ------------------------------------------------------------------
    def resolve_node(self, node_id_or_title: str) -> tuple[str, Any]:
        scheme = self.current_scheme()
        if scheme is None:
            raise RuntimeError(
                "No active workflow loaded. Call orange_open_workflow or orange_create_workflow first."
            )
        self._sync_node_map(scheme)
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

    @staticmethod
    def widget_messages(widget: Any) -> list[dict[str, str]]:
        msgs: list[dict[str, str]] = []
        for group in getattr(widget, "message_groups", ()):
            sev = getattr(group, "severity", 0)
            sev_name = {1: "info", 2: "warning", 3: "error"}.get(int(sev), str(sev))
            for msg in getattr(group, "active", ()):
                msgs.append({"severity": sev_name, "text": msg.formatted})
        return msgs

    def list_widgets(self) -> dict[str, Any]:
        scheme = self.require_scheme()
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
                    "visible": bool(w.isVisible()) if w else False,
                    "messages": self.widget_messages(w) if w else [],
                }
            )
        wp = self.workflow_path()
        return {"workflow_path": str(wp) if wp else None, "widgets": items}

    def get_workflow_graph(self) -> dict[str, Any]:
        scheme = self.require_scheme()
        sm = scheme.signal_manager
        nodes_out = []
        for nid, node in self._id_to_node.items():
            w = scheme.widget_for_node(node)
            nodes_out.append(
                {
                    "node_id": nid,
                    "title": node.title,
                    "name": node.description.name,
                    "qualified_name": node.description.qualified_name,
                    "position": list(node.position) if node.position else None,
                    "inputs": [c.name for c in node.input_channels()],
                    "outputs": [c.name for c in node.output_channels()],
                    "is_blocking": bool(w.isBlocking()) if w else False,
                    "visible": bool(w.isVisible()) if w else False,
                    "messages": self.widget_messages(w) if w else [],
                }
            )
        links_out = []
        for link in scheme.links:
            sigs = sm.signals_on_link(link)
            links_out.append(
                {
                    "source_node_id": self._node_to_id.get(link.source_node),
                    "source_title": link.source_node.title,
                    "source_channel": link.source_channel.name,
                    "target_node_id": self._node_to_id.get(link.sink_node),
                    "target_title": link.sink_node.title,
                    "target_channel": link.sink_channel.name,
                    "enabled": bool(link.enabled),
                    "has_active_signal": bool(sigs),
                }
            )
        wp = self.workflow_path()
        return {
            "workflow_path": str(wp) if wp else None,
            "basedir": str(self._basedir) if self._basedir else None,
            "desktop_window": self.active_window() is not None,
            "node_count": len(nodes_out),
            "link_count": len(links_out),
            "nodes": nodes_out,
            "links": links_out,
        }

    def inspect_widget_controls(self, node_id_or_title: str) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        return _inspect_widget_controls(nid, node, w)

    def configure_widget(
        self,
        node_id_or_title: str,
        settings: dict[str, Any] | None = None,
        python_script: str | None = None,
        button_text: str | None = None,
        trigger_commit: bool = True,
        wait_timeout: float = 60.0,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        res = _configure_widget(
            w,
            settings=settings,
            python_script=python_script,
            button_text=button_text,
            trigger_commit=trigger_commit,
        )
        settled = self.wait_until_idle(timeout_sec=wait_timeout)
        return {
            "node_id": nid,
            "title": node.title,
            "settled": settled,
            "messages": self.widget_messages(w),
            **res,
        }

    def inspect_widget_signals(self, node_id_or_title: str) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        return _inspect_widget_signals(scheme, nid, node, w)

    def read_widget_table(
        self,
        node_id_or_title: str,
        channel: str | None = None,
        offset: int = 0,
        limit: int = 50,
        columns: list[str] | None = None,
        direction: str = "output",
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        return _read_widget_table(
            scheme,
            nid,
            node,
            w,
            channel=channel,
            offset=offset,
            limit=limit,
            columns=columns,
            direction=direction,
        )

    def export_widget_data(
        self,
        node_id_or_title: str,
        output_path: str,
        channel: str | None = None,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        return _export_widget_data(scheme, nid, node, w, output_path=output_path, channel=channel)

    def get_widget_report(self, node_id_or_title: str, save_html_path: str | None = None) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        return _get_widget_report(nid, node, w, save_html_path=save_html_path)

    def build_workflow_report(
        self,
        output_html_path: str,
        node_ids: list[str] | None = None,
        include_canvas: bool = True,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        out = Path(output_html_path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)

        sections: list[str] = []
        if include_canvas and self._id_to_node:
            canvas_tmp = out.with_suffix(".canvas.png")
            self.capture_canvas(canvas_tmp)
            b64 = base64.b64encode(canvas_tmp.read_bytes()).decode("ascii")
            try:
                canvas_tmp.unlink()
            except OSError:
                pass
            sections.append(
                "<section class='section'><h1>Workflow Canvas</h1>"
                f"<div class='content'><img style='max-width:100%;height:auto;' src='data:image/png;base64,{b64}'/></div></section>"
            )

        targets = node_ids if node_ids is not None else list(self._id_to_node.keys())
        included: list[str] = []
        for nid in targets:
            rid, node = self.resolve_node(nid)
            w = scheme.widget_for_node(node)
            try:
                rep = _get_widget_report(rid, node, w)
                if rep["report_html"]:
                    sections.append(rep["report_html"])
                    included.append(f"{rid}:{node.title}")
            except Exception as exc:
                sections.append(
                    f"<section class='section'><h2>{html_lib.escape(node.title)}</h2>"
                    f"<p>Report unavailable: {html_lib.escape(str(exc))}</p></section>"
                )

        wp = self.workflow_path()
        title = scheme.title or (wp.name if wp else "Orange Workflow Report")
        html_doc = (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{html_lib.escape(title)}</title>"
            "<style>body{font-family:Segoe UI,Arial,sans-serif;max-width:1040px;margin:28px auto;color:#222;line-height:1.45;}"
            ".section{border:1px solid #d7dee8;border-radius:6px;padding:16px 20px;margin:18px 0;background:#fff;}"
            "h1,h2{color:#1F3A5F;margin-top:0;}table{border-collapse:collapse;width:100%;margin:10px 0;}"
            "th,td{border:1px solid #d0d7de;padding:6px 10px;text-align:left;}th{background:#f3f6fa;}"
            "</style></head><body>"
            f"<h1>{html_lib.escape(title)}</h1>"
            + "\n".join(sections)
            + "</body></html>"
        )
        out.write_text(html_doc, encoding="utf-8")
        return {
            "output_path": str(out),
            "sections_included": len(included),
            "nodes": included,
        }

    def export_widget_plot(
        self,
        node_id_or_title: str,
        output_path: str,
        fmt: str = "auto",
        width: int = 1080,
        height: int = 700,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        was_visible = bool(w.isVisible())
        res = _export_widget_plot(
            nid,
            node,
            w,
            output_path=output_path,
            fmt=fmt,
            width=width,
            height=height,
            pump_fn=self.pump_event_loop,
        )
        if was_visible:
            w.show()
        return res

    def _first_output_value(self, node: Any) -> Any:
        scheme = self.current_scheme()
        sm = scheme.signal_manager
        for ch in node.output_channels():
            for link in scheme.find_links(source_node=node, source_channel=ch):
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

    def get_widget_summary(self, node_id_or_title: str, sample_rows: int = 5) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        return extract_universal_summary(
            scheme,
            nid,
            node,
            w,
            messages=self.widget_messages(w),
            first_output_fn=self._first_output_value,
            sample_rows=sample_rows,
        )

    # ------------------------------------------------------------------
    # Live Desktop GUI interactions (window focus, popups, undo/redo)
    # ------------------------------------------------------------------
    def bring_to_front(self) -> dict[str, Any]:
        win = self.active_window()
        if win is None:
            raise RuntimeError("No live Orange Desktop window is attached.")
        from PyQt5.QtCore import Qt

        if win.windowState() & Qt.WindowMinimized:
            win.setWindowState((win.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        win.show()
        win.raise_()
        win.activateWindow()
        self.pump_event_loop(80)
        return {"title": win.windowTitle(), "visible": bool(win.isVisible())}

    def open_widget_window(
        self,
        node_id_or_title: str,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        if width and height:
            w.resize(width, height)
        w.show()
        w.raise_()
        w.activateWindow()
        self.pump_event_loop(120)
        return {"node_id": nid, "title": node.title, "visible": bool(w.isVisible())}

    def close_widget_window(self, node_id_or_title: str) -> dict[str, Any]:
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        w.hide()
        self.pump_event_loop(50)
        return {"node_id": nid, "title": node.title, "visible": bool(w.isVisible())}

    def undo(self) -> dict[str, Any]:
        doc = self.current_document()
        if doc is None or not hasattr(doc, "undoStack"):
            raise RuntimeError("Undo requires an active CanvasMainWindow document.")
        stack = doc.undoStack()
        did = bool(stack.canUndo())
        if did:
            stack.undo()
            self.wait_until_idle(timeout_sec=15.0, quiet_sec=0.3)
        self.sync()
        return {"undone": did, "can_undo": bool(stack.canUndo()), "can_redo": bool(stack.canRedo())}

    def redo(self) -> dict[str, Any]:
        doc = self.current_document()
        if doc is None or not hasattr(doc, "undoStack"):
            raise RuntimeError("Redo requires an active CanvasMainWindow document.")
        stack = doc.undoStack()
        did = bool(stack.canRedo())
        if did:
            stack.redo()
            self.wait_until_idle(timeout_sec=15.0, quiet_sec=0.3)
        self.sync()
        return {"redone": did, "can_undo": bool(stack.canUndo()), "can_redo": bool(stack.canRedo())}

    # ------------------------------------------------------------------
    # Canvas & widget screenshot rendering
    # ------------------------------------------------------------------
    def _ensure_editor(self) -> Any:
        win = self.active_window()
        if win is not None:
            return win.current_document()

        scheme = self.require_scheme()
        if self._editor is None:
            from orangecanvas.document.schemeedit import SchemeEditWidget

            editor = SchemeEditWidget()
            editor.setRegistry(self._get_registry())
            editor.setScheme(scheme)
            self._editor = editor
        return self._editor

    def capture_canvas(
        self,
        output_path: str | Path,
        scale: float = 2.0,
        clear_selection: bool = True,
    ) -> dict[str, Any]:
        from PyQt5.QtCore import QRectF
        from PyQt5.QtGui import QColor, QImage, QPainter

        scheme = self.require_scheme()
        win = self.active_window()
        editor = self._ensure_editor()
        if win is None:
            editor.resize(1400, 900)
            editor.show()
        self.pump_event_loop(250)

        scene = editor.scene()
        if clear_selection:
            scene.clearSelection()
            self.pump_event_loop(60)

        rect = scene.itemsBoundingRect().adjusted(-40, -40, 40, 40)
        if rect.isEmpty():
            from PyQt5.QtCore import QRectF as _RectF

            rect = _RectF(0, 0, 800, 500)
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
        if win is None:
            editor.hide()

        return {
            "output_path": str(out),
            "width": w_px,
            "height": h_px,
            "node_count": len(scheme.nodes),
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
        scheme = self.require_scheme()
        nid, node = self.resolve_node(node_id_or_title)
        w = scheme.widget_for_node(node)
        cls_name = type(w).__name__
        was_visible = bool(w.isVisible())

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
            self.pump_event_loop(wait_ms)

        if dismiss_advice:
            from orangewidget.widget import MessageOverlayWidget

            for bar in w.findChildren(MessageOverlayWidget):
                bar.hide()
            self.pump_event_loop(60)

        out = Path(output_path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        pixmap = w.grab()
        pixmap.save(str(out))
        if not was_visible:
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
            self.pump_event_loop(300)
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
            self.pump_event_loop(150)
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
        self.require_scheme()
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
            resolved_id, node = self.resolve_node(nid)
            fname = f"{seq:02d}_{safe_filename(node.title)}_{resolved_id}.png"
            res = self.capture_widget(resolved_id, out_dir / fname, width=width, height=height)
            captured.append({"kind": "widget", **res})
            seq += 1

        return {
            "output_dir": str(out_dir),
            "count": len(captured),
            "files": captured,
        }
