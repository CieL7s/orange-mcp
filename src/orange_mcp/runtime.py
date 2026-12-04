"""Runtime coordinator supporting both embedded Qt workflows and attached live Orange Desktop windows."""

from __future__ import annotations

import importlib.metadata
import sys
import tempfile
import warnings
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

from ._helpers import json_safe, summarize_table
from .live_bridge import (
    LiveBridgeClient,
    discover_instances,
    launch_live_desktop,
    resolve_instance_client,
)
from .scheme_session import SchemeSession


class OrangeRuntime:
    """Manages Qt execution and seamlessly routes between local SchemeSession and live Orange Desktop."""

    def __init__(self) -> None:
        self._app: Any = None
        self._registry: Any = None
        self._dispatcher: Any = None
        self._bridge: LiveBridgeClient | None = None
        self._session = SchemeSession(self.ensure_registry)

    # ------------------------------------------------------------------
    # Qt lifecycle & thread marshaling
    # ------------------------------------------------------------------
    def ensure_qt(self) -> Any:
        """Initialize ``QApplication`` (with WebEngine OpenGL sharing) on the current thread."""
        if self._app is not None:
            return self._app

        from PyQt5 import QtWebEngineWidgets  # noqa: F401 - must precede QApplication
        from PyQt5.QtCore import QObject, Qt, pyqtSignal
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
        return app

    def run_on_qt(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Execute ``fn`` on the Qt application thread and return its result."""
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

    def ensure_registry(self, force_refresh: bool = False) -> Any:
        """Discover and cache installed Orange3 core and add-on widget descriptions."""
        if self._registry is not None and not force_refresh:
            return self._registry

        self.ensure_qt()
        from Orange.canvas import config as orange_config
        from orangecanvas import config as oc_config
        from orangecanvas.registry import WidgetRegistry, cache, set_global_registry
        from orangecanvas.registry.qt import QtRegistryHandler

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            cfg = orange_config.Config()
            oc_config.set_default(cfg)
            cfg.init()

            reg = WidgetRegistry()
            handler = QtRegistryHandler(registry=reg)
            cached = {} if force_refresh else cache.registry_cache()
            wd = cfg.widget_discovery(handler, cached_descriptions=cached)
            wd.run(cfg.widgets_entry_points())
            cache.save_registry_cache(wd.cached_descriptions)

        set_global_registry(reg)
        self._registry = reg
        return reg

    def invalidate_registry(self) -> None:
        self._registry = None

    def shutdown_local(self) -> None:
        """Release local embedded workflow resources without disturbing detached desktop windows."""
        self._bridge = None
        self.run_on_qt(self._session.close_workflow, keep_empty_in_window=False)

    # ------------------------------------------------------------------
    # Unified dispatch: remote live desktop bridge vs local Qt session
    # ------------------------------------------------------------------
    def _dispatch(self, method_name: str, **kwargs: Any) -> Any:
        if self._bridge is not None:
            try:
                return self._bridge.call(method_name, **kwargs)
            except ConnectionError:
                self._bridge = None
                raise
        fn = getattr(self._session, method_name)
        return self.run_on_qt(fn, **kwargs)

    # ------------------------------------------------------------------
    # Live Orange Desktop attachment & interactive window control
    # ------------------------------------------------------------------
    def live_list_instances(self) -> dict[str, Any]:
        items = discover_instances(cleanup_stale=True)
        attached_pid = self._bridge.pid if self._bridge is not None else None
        for item in items:
            item["attached"] = bool(attached_pid and item["pid"] == attached_pid)
        return {
            "count": len(items),
            "attached_pid": attached_pid,
            "instances": items,
        }

    def live_launch(
        self,
        ows_path: str | None = None,
        attach: bool = True,
        transfer_current_workflow: bool = True,
        show_welcome: bool = False,
        wait_timeout: float = 90.0,
    ) -> dict[str, Any]:
        """Launch a visible Orange Desktop GUI window and optionally attach MCP control to it."""
        path_to_open: str | None = ows_path
        temp_file: Path | None = None

        if path_to_open is None and transfer_current_workflow:
            has_local = self.run_on_qt(
                lambda: self._session.current_scheme() is not None and len(self._session.current_scheme().nodes) > 0
            )
            if has_local:
                fd, tmp = tempfile.mkstemp(prefix="orange_mcp_handoff_", suffix=".ows")
                import os

                os.close(fd)
                temp_file = Path(tmp)
                self.run_on_qt(self._session.save_workflow, str(temp_file), pretty=True)
                path_to_open = str(temp_file)

        try:
            client = launch_live_desktop(
                ows_path=path_to_open,
                show_welcome=show_welcome,
                wait_timeout=wait_timeout,
            )
        finally:
            if temp_file is not None:
                temp_file.unlink(missing_ok=True)

        if attach:
            self.run_on_qt(self._session.close_workflow, keep_empty_in_window=False)
            self._bridge = client

        health = client.health()
        return {
            "launched": True,
            "attached": attach,
            "pid": client.pid,
            "port": client.port,
            "title": health.get("title"),
            "workflow_path": health.get("workflow_path"),
            "node_count": health.get("node_count", 0),
            "link_count": health.get("link_count", 0),
        }

    def live_attach(self, pid_or_port: int | None = None) -> dict[str, Any]:
        client = resolve_instance_client(pid_or_port=pid_or_port)
        self.run_on_qt(self._session.close_workflow, keep_empty_in_window=False)
        self._bridge = client
        health = client.health()
        graph = client.call("get_workflow_graph")
        return {
            "attached": True,
            "pid": client.pid,
            "port": client.port,
            "title": health.get("title"),
            **graph,
        }

    def live_detach(self) -> dict[str, Any]:
        prev = self._bridge.pid if self._bridge is not None else None
        self._bridge = None
        return {"detached": prev is not None, "previous_pid": prev}

    def _require_bridge(self) -> LiveBridgeClient:
        if self._bridge is None:
            raise RuntimeError(
                "Not attached to a live Orange Desktop window. Call `orange_live_launch` or `orange_live_attach` first."
            )
        return self._bridge

    def live_bring_to_front(self) -> dict[str, Any]:
        return self._require_bridge().call("bring_to_front")

    def live_open_widget(
        self,
        node_id_or_title: str,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        return self._dispatch("open_widget_window", node_id_or_title=node_id_or_title, width=width, height=height)

    def live_close_widget(self, node_id_or_title: str) -> dict[str, Any]:
        return self._dispatch("close_widget_window", node_id_or_title=node_id_or_title)

    def live_undo(self) -> dict[str, Any]:
        return self._require_bridge().call("undo")

    def live_redo(self) -> dict[str, Any]:
        return self._require_bridge().call("redo")

    def live_close_app(self) -> dict[str, Any]:
        client = self._require_bridge()
        res = client.call("quit_app")
        self._bridge = None
        return res

    # ------------------------------------------------------------------
    # Environment info & proxied workflow operations
    # ------------------------------------------------------------------
    def environment_info(self) -> dict[str, Any]:
        core_pkgs = [
            "Orange3",
            "orange-canvas-core",
            "orange-widget-base",
            "PyQt5",
            "PyQtWebEngine",
            "mcp",
            "scikit-learn",
            "pandas",
            "numpy",
            "scipy",
        ]
        versions: dict[str, str | None] = {}
        for name in core_pkgs:
            try:
                versions[name] = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                versions[name] = None

        addons: dict[str, str] = {}
        for dist in sorted(importlib.metadata.distributions(), key=lambda d: d.metadata.get("Name", "").lower()):
            pkg_name = dist.metadata.get("Name", "")
            low = pkg_name.lower()
            if low.startswith(("orange3-", "orange-")) and low not in {"orange-canvas-core", "orange-widget-base"}:
                addons[pkg_name] = dist.version

        live_state: dict[str, Any] = {}
        if self._bridge is not None:
            try:
                live_state = self._bridge.health()
            except Exception:
                self._bridge = None

        wp = live_state.get("workflow_path") if live_state else (
            str(self._session.workflow_path()) if self._session.workflow_path() else None
        )
        node_count = live_state.get("node_count") if live_state else len(self._session._id_to_node)

        info: dict[str, Any] = {
            "python_version": sys.version.split()[0],
            "platform": sys.platform,
            "packages": versions,
            "installed_addons": addons,
            "registry_initialized": self._registry is not None,
            "live_desktop_attached": self._bridge is not None,
            "live_desktop_pid": self._bridge.pid if self._bridge is not None else None,
            "active_workflow": wp,
            "active_node_count": node_count,
        }
        if self._registry is not None:
            info["registered_widget_count"] = len(self._registry.widgets())
            info["registered_category_count"] = len(self._registry.categories())
        return info

    def create_workflow(self, title: str = "", description: str = "", basedir: str | None = None) -> dict[str, Any]:
        return self._dispatch("create_workflow", title=title, description=description, basedir=basedir)

    def open_workflow(
        self,
        ows_path: str | Path,
        basedir: str | Path | None = None,
        wait_timeout: float = 90.0,
        auto_commit_manual_nodes: bool = True,
    ) -> dict[str, Any]:
        return self._dispatch(
            "open_workflow",
            ows_path=str(ows_path),
            basedir=str(basedir) if basedir else None,
            wait_timeout=wait_timeout,
            auto_commit_manual_nodes=auto_commit_manual_nodes,
        )

    def save_workflow(self, output_path: str | Path, pretty: bool = True) -> dict[str, Any]:
        return self._dispatch("save_workflow", output_path=str(output_path), pretty=pretty)

    def close_workflow(self) -> dict[str, Any]:
        return self._dispatch("close_workflow")

    def get_workflow_graph(self) -> dict[str, Any]:
        return self._dispatch("get_workflow_graph")

    def list_widgets(self) -> dict[str, Any]:
        return self._dispatch("list_widgets")

    def add_node(
        self,
        widget_name_or_qname: str,
        title: str | None = None,
        position: list[float] | None = None,
        settings: dict[str, Any] | None = None,
        python_script: str | None = None,
        wait_timeout: float = 45.0,
    ) -> dict[str, Any]:
        return self._dispatch(
            "add_node",
            widget_name_or_qname=widget_name_or_qname,
            title=title,
            position=position,
            settings=settings,
            python_script=python_script,
            wait_timeout=wait_timeout,
        )

    def remove_node(self, node_id_or_title: str) -> dict[str, Any]:
        return self._dispatch("remove_node", node_id_or_title=node_id_or_title)

    def connect_nodes(
        self,
        source_node: str,
        target_node: str,
        source_channel: str | None = None,
        target_channel: str | None = None,
        wait_timeout: float = 60.0,
    ) -> dict[str, Any]:
        return self._dispatch(
            "connect_nodes",
            source_node=source_node,
            target_node=target_node,
            source_channel=source_channel,
            target_channel=target_channel,
            wait_timeout=wait_timeout,
        )

    def disconnect_nodes(
        self,
        source_node: str,
        target_node: str,
        source_channel: str | None = None,
        target_channel: str | None = None,
    ) -> dict[str, Any]:
        return self._dispatch(
            "disconnect_nodes",
            source_node=source_node,
            target_node=target_node,
            source_channel=source_channel,
            target_channel=target_channel,
        )

    def inspect_widget_controls(self, node_id_or_title: str) -> dict[str, Any]:
        return self._dispatch("inspect_widget_controls", node_id_or_title=node_id_or_title)

    def configure_widget(
        self,
        node_id_or_title: str,
        settings: dict[str, Any] | None = None,
        python_script: str | None = None,
        button_text: str | None = None,
        trigger_commit: bool = True,
        wait_timeout: float = 60.0,
    ) -> dict[str, Any]:
        return self._dispatch(
            "configure_widget",
            node_id_or_title=node_id_or_title,
            settings=settings,
            python_script=python_script,
            button_text=button_text,
            trigger_commit=trigger_commit,
            wait_timeout=wait_timeout,
        )

    def inspect_widget_signals(self, node_id_or_title: str) -> dict[str, Any]:
        return self._dispatch("inspect_widget_signals", node_id_or_title=node_id_or_title)

    def read_widget_table(
        self,
        node_id_or_title: str,
        channel: str | None = None,
        offset: int = 0,
        limit: int = 50,
        columns: list[str] | None = None,
        direction: str = "output",
    ) -> dict[str, Any]:
        return self._dispatch(
            "read_widget_table",
            node_id_or_title=node_id_or_title,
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
        return self._dispatch(
            "export_widget_data",
            node_id_or_title=node_id_or_title,
            output_path=str(output_path),
            channel=channel,
        )

    def get_widget_summary(self, node_id_or_title: str, sample_rows: int = 5) -> dict[str, Any]:
        return self._dispatch("get_widget_summary", node_id_or_title=node_id_or_title, sample_rows=sample_rows)

    def get_widget_report(self, node_id_or_title: str, save_html_path: str | None = None) -> dict[str, Any]:
        return self._dispatch("get_widget_report", node_id_or_title=node_id_or_title, save_html_path=save_html_path)

    def build_workflow_report(
        self,
        output_html_path: str,
        node_ids: list[str] | None = None,
        include_canvas: bool = True,
    ) -> dict[str, Any]:
        return self._dispatch(
            "build_workflow_report",
            output_html_path=str(output_html_path),
            node_ids=node_ids,
            include_canvas=include_canvas,
        )

    def export_widget_plot(
        self,
        node_id_or_title: str,
        output_path: str,
        fmt: str = "auto",
        width: int = 1080,
        height: int = 700,
    ) -> dict[str, Any]:
        return self._dispatch(
            "export_widget_plot",
            node_id_or_title=node_id_or_title,
            output_path=str(output_path),
            fmt=fmt,
            width=width,
            height=height,
        )

    def capture_canvas(
        self,
        output_path: str | Path,
        scale: float = 2.0,
        clear_selection: bool = True,
    ) -> dict[str, Any]:
        return self._dispatch(
            "capture_canvas",
            output_path=str(output_path),
            scale=scale,
            clear_selection=clear_selection,
        )

    def capture_widget(
        self,
        node_id_or_title: str,
        output_path: str | Path,
        width: int = 1080,
        height: int = 700,
        dismiss_advice: bool = True,
        doc_index: int | None = None,
        learner_index: int | None = None,
    ) -> dict[str, Any]:
        return self._dispatch(
            "capture_widget",
            node_id_or_title=node_id_or_title,
            output_path=str(output_path),
            width=width,
            height=height,
            dismiss_advice=dismiss_advice,
            doc_index=doc_index,
            learner_index=learner_index,
        )

    def capture_all_widgets(
        self,
        output_dir: str | Path,
        include_canvas: bool = True,
        node_ids: list[str] | None = None,
        width: int = 1080,
        height: int = 700,
    ) -> dict[str, Any]:
        return self._dispatch(
            "capture_all_widgets",
            output_dir=str(output_dir),
            include_canvas=include_canvas,
            node_ids=node_ids,
            width=width,
            height=height,
        )

    @classmethod
    def _json_safe(cls, val: Any) -> Any:
        return json_safe(val)

    @staticmethod
    def _summarize_table(table: Any, sample_rows: int = 5) -> dict[str, Any]:
        return summarize_table(table, sample_rows=sample_rows)
