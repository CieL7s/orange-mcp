"""Live interactive Orange Data Mining Desktop launcher, localhost RPC bridge, and client."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

INSTANCES_DIR = Path.home() / ".orange-mcp" / "instances"


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        process_query_limited = 0x1000
        still_active = 259
        handle = ctypes.windll.kernel32.OpenProcess(process_query_limited, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok and exit_code.value == still_active)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class LiveBridgeClient:
    """HTTP JSON-RPC client talking to a live running Orange Desktop window."""

    def __init__(self, pid: int, port: int, token: str, info: dict[str, Any] | None = None) -> None:
        self.pid = int(pid)
        self.port = int(port)
        self.token = token
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.initial_info = dict(info or {})

    def health(self, timeout: float = 2.0) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}/health",
            headers={"Authorization": f"Bearer {self.token}"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def call(self, method: str, timeout: float = 120.0, **params: Any) -> Any:
        body = json.dumps({"method": method, "params": params}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/rpc",
            data=body,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Authorization": f"Bearer {self.token}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                err_obj = json.loads(raw)
                msg = err_obj.get("error", raw)
            except Exception:
                msg = raw
            raise RuntimeError(f"Live Orange Desktop error ({exc.code}): {msg}") from exc
        except urllib.error.URLError as exc:
            raise ConnectionError(
                f"Lost connection to live Orange Desktop (pid={self.pid}, port={self.port}): {exc.reason}"
            ) from exc

        if not payload.get("ok"):
            raise RuntimeError(payload.get("error") or "Unknown live bridge error")
        return payload.get("result")


def discover_instances(cleanup_stale: bool = True) -> list[dict[str, Any]]:
    """Return metadata for every live Orange Desktop window hosting an MCP bridge."""
    INSTANCES_DIR.mkdir(parents=True, exist_ok=True)
    found: list[dict[str, Any]] = []
    for path in sorted(INSTANCES_DIR.glob("orange_*.json")):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            pid = int(meta["pid"])
            port = int(meta["port"])
            token = str(meta["token"])
        except Exception:
            if cleanup_stale:
                path.unlink(missing_ok=True)
            continue

        if not _is_pid_alive(pid):
            if cleanup_stale:
                path.unlink(missing_ok=True)
            continue

        client = LiveBridgeClient(pid=pid, port=port, token=token, info=meta)
        try:
            state = client.health(timeout=1.5)
        except Exception:
            if cleanup_stale and not _is_pid_alive(pid):
                path.unlink(missing_ok=True)
            continue

        found.append(
            {
                "pid": pid,
                "port": port,
                "title": state.get("title", ""),
                "workflow_path": state.get("workflow_path"),
                "node_count": state.get("node_count", 0),
                "link_count": state.get("link_count", 0),
                "started_at": meta.get("started_at"),
                "instance_file": str(path),
            }
        )
    return found


def resolve_instance_client(pid_or_port: int | None = None) -> LiveBridgeClient:
    """Resolve a live ``LiveBridgeClient`` by PID, port, or default single running instance."""
    live = discover_instances(cleanup_stale=True)
    if not live:
        raise RuntimeError(
            "No live Orange Desktop instance is running. Launch one with `orange_live_launch` or `orange-live`."
        )

    chosen: dict[str, Any] | None = None
    if pid_or_port is None:
        if len(live) == 1:
            chosen = live[0]
        else:
            desc = ", ".join(f"pid={item['pid']} port={item['port']}" for item in live)
            raise ValueError(f"Multiple live Orange Desktop windows are running; specify pid_or_port ({desc}).")
    else:
        for item in live:
            if item["pid"] == pid_or_port or item["port"] == pid_or_port:
                chosen = item
                break
        if chosen is None:
            raise ValueError(f"No live Orange Desktop instance matched pid_or_port={pid_or_port!r}.")

    meta = json.loads(Path(chosen["instance_file"]).read_text(encoding="utf-8"))
    return LiveBridgeClient(
        pid=int(meta["pid"]),
        port=int(meta["port"]),
        token=str(meta["token"]),
        info=chosen,
    )


def _desktop_python_executable() -> str:
    py = Path(sys.executable)
    if sys.platform == "win32":
        pyw = py.with_name("pythonw.exe")
        if pyw.is_file():
            return str(pyw)
    return str(py)


def _registry_cache_exists() -> bool:
    try:
        from orangecanvas import config as oc_config

        return (Path(oc_config.cache_dir()) / "widget-registry.pck").is_file()
    except Exception:
        return False


def _has_launch_file(launch_id: str) -> bool:
    for p in INSTANCES_DIR.glob("orange_*.json"):
        try:
            if p.is_file() and json.loads(p.read_text(encoding="utf-8")).get("launch_id") == launch_id:
                return True
        except (OSError, json.JSONDecodeError):
            continue
    return False


def launch_live_desktop(
    ows_path: str | Path | None = None,
    port: int = 0,
    show_welcome: bool = False,
    wait_timeout: float = 90.0,
) -> LiveBridgeClient:
    """Spawn an interactive Orange Desktop GUI window and wait until its bridge responds."""
    launch_id = secrets.token_hex(8)
    cmd = [
        _desktop_python_executable(),
        "-m",
        "orange_mcp.live_bridge",
        "--bridge-port",
        str(port),
        "--launch-id",
        launch_id,
    ]
    if not show_welcome:
        cmd.extend(["--no-splash", "--no-welcome"])
    if _registry_cache_exists():
        cmd.append("--no-discovery")

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        popen_kwargs["creationflags"] = create_no_window | new_group
    else:
        popen_kwargs["start_new_session"] = True

    INSTANCES_DIR.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(cmd, **popen_kwargs)
    deadline = time.monotonic() + wait_timeout

    while time.monotonic() < deadline:
        for inst_file in INSTANCES_DIR.glob("orange_*.json"):
            try:
                meta = json.loads(inst_file.read_text(encoding="utf-8"))
                if meta.get("launch_id") != launch_id:
                    continue
                client = LiveBridgeClient(
                    pid=int(meta["pid"]),
                    port=int(meta["port"]),
                    token=str(meta["token"]),
                    info=meta,
                )
                state = client.health(timeout=4.0)
                if state.get("ok"):
                    if ows_path:
                        client.call("open_workflow", ows_path=str(Path(ows_path).resolve()))
                    return client
            except Exception:
                pass
        if proc.poll() is not None and not _has_launch_file(launch_id):
            # Give a tiny grace period in case a trampoline stub exited right after launching child
            time.sleep(0.3)
        time.sleep(0.25)

    raise TimeoutError(f"Timed out waiting {wait_timeout}s for live Orange Desktop window (launch_id={launch_id}).")


# ----------------------------------------------------------------------
# Desktop-side Host Server running inside MainWindow
# ----------------------------------------------------------------------
def _make_qt_dispatcher() -> Any:
    from PyQt5.QtCore import QObject, Qt, pyqtSignal

    class _QtDispatcher(QObject):
        invoke_signal = pyqtSignal(object)

        def __init__(self) -> None:
            super().__init__()
            self.invoke_signal.connect(self._run, Qt.QueuedConnection)

        def _run(self, payload: tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any], Future[Any]]) -> None:
            fn, args, kwargs, fut = payload
            try:
                fut.set_result(fn(*args, **kwargs))
            except BaseException as exc:
                fut.set_exception(exc)

        def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
            fut: Future[Any] = Future()
            self.invoke_signal.emit((fn, args, kwargs, fut))
            return fut.result()

    return _QtDispatcher()


def main_desktop(argv: list[str] | None = None) -> int:
    """Launch genuine Orange Data Mining Desktop with the authenticated localhost MCP bridge."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    raw_argv = list(sys.argv if argv is None else [sys.argv[0], *argv])

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--bridge-port", type=int, default=0)
    parser.add_argument("--launch-id", type=str, default=None)
    bridge_opts, orange_rest = parser.parse_known_args(raw_argv[1:])
    orange_argv = [raw_argv[0], *orange_rest]

    # PyQtWebEngine must load before CanvasApplication (QApplication) starts
    from PyQt5 import QtWebEngineWidgets  # noqa: F401
    from PyQt5.QtCore import QCoreApplication, Qt, QTimer
    from PyQt5.QtWidgets import QLabel

    if QCoreApplication.instance() is None:
        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

    from Orange.canvas.__main__ import OMain
    from .scheme_session import SchemeSession

    token = secrets.token_urlsafe(24)

    class BridgeOMain(OMain):
        def __init__(self) -> None:
            super().__init__()
            self._bridge_httpd: ThreadingHTTPServer | None = None
            self._bridge_file: Path | None = None
            self._session: SchemeSession | None = None
            self._dispatcher: Any = None

        def setup_main_window(self):
            window = super().setup_main_window()
            self._dispatcher = _make_qt_dispatcher()
            self._session = SchemeSession(lambda: self.registry, main_window=window)
            session = self._session
            dispatcher = self._dispatcher
            app = self.application

            def _health_info() -> dict[str, Any]:
                win = session.active_window() or window
                sync_state = session.sync()
                return {
                    "ok": True,
                    "pid": os.getpid(),
                    "title": win.windowTitle() if win else "Orange",
                    **sync_state,
                }

            def _quit_app() -> dict[str, Any]:
                try:
                    doc = window.current_document()
                    if doc is not None:
                        doc.setModified(False)
                except Exception:
                    pass
                QTimer.singleShot(80, app.quit)
                return {"closing": True, "pid": os.getpid()}

            rpc_map: dict[str, Callable[..., Any]] = {
                "ping": lambda: {"ok": True, "pid": os.getpid()},
                "sync": session.sync,
                "create_workflow": session.create_workflow,
                "open_workflow": session.open_workflow,
                "save_workflow": session.save_workflow,
                "close_workflow": session.close_workflow,
                "get_workflow_graph": session.get_workflow_graph,
                "list_widgets": session.list_widgets,
                "add_node": session.add_node,
                "remove_node": session.remove_node,
                "connect_nodes": session.connect_nodes,
                "disconnect_nodes": session.disconnect_nodes,
                "inspect_widget_controls": session.inspect_widget_controls,
                "configure_widget": session.configure_widget,
                "inspect_widget_signals": session.inspect_widget_signals,
                "read_widget_table": session.read_widget_table,
                "export_widget_data": session.export_widget_data,
                "get_widget_summary": session.get_widget_summary,
                "get_widget_report": session.get_widget_report,
                "build_workflow_report": session.build_workflow_report,
                "export_widget_plot": session.export_widget_plot,
                "capture_canvas": session.capture_canvas,
                "capture_widget": session.capture_widget,
                "capture_all_widgets": session.capture_all_widgets,
                "bring_to_front": session.bring_to_front,
                "open_widget_window": session.open_widget_window,
                "close_widget_window": session.close_widget_window,
                "undo": session.undo,
                "redo": session.redo,
                "quit_app": _quit_app,
            }

            class _Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args: Any) -> None:
                    return

                def _authorized(self) -> bool:
                    auth = self.headers.get("Authorization", "")
                    return secrets.compare_digest(auth, f"Bearer {token}")

                def _send_json(self, code: int, data: dict[str, Any]) -> None:
                    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def do_GET(self) -> None:
                    if not self._authorized():
                        self._send_json(401, {"ok": False, "error": "Unauthorized"})
                        return
                    if self.path == "/health":
                        try:
                            info = dispatcher.call(_health_info)
                            self._send_json(200, info)
                        except Exception as exc:
                            self._send_json(500, {"ok": False, "error": str(exc)})
                        return
                    self._send_json(404, {"ok": False, "error": "Not found"})

                def do_POST(self) -> None:
                    if not self._authorized():
                        self._send_json(401, {"ok": False, "error": "Unauthorized"})
                        return
                    if self.path != "/rpc":
                        self._send_json(404, {"ok": False, "error": "Not found"})
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        req = json.loads(raw.decode("utf-8"))
                        method = str(req["method"])
                        params = dict(req.get("params") or {})
                        fn = rpc_map.get(method)
                        if fn is None:
                            self._send_json(404, {"ok": False, "error": f"Unknown RPC method: {method}"})
                            return
                        result = dispatcher.call(fn, **params)
                        self._send_json(200, {"ok": True, "result": result})
                    except Exception as exc:
                        self._send_json(
                            400,
                            {
                                "ok": False,
                                "error": f"{type(exc).__name__}: {exc}",
                                "traceback": traceback.format_exc(),
                            },
                        )

            httpd = ThreadingHTTPServer(("127.0.0.1", bridge_opts.bridge_port), _Handler)
            httpd.daemon_threads = True
            self._bridge_httpd = httpd
            actual_port = httpd.server_address[1]

            INSTANCES_DIR.mkdir(parents=True, exist_ok=True)
            inst_file = INSTANCES_DIR / f"orange_{os.getpid()}.json"
            self._bridge_file = inst_file
            inst_file.write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "port": actual_port,
                        "token": token,
                        "launch_id": bridge_opts.launch_id,
                        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "executable": sys.executable,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            try:
                badge = QLabel(f"MCP Live: 127.0.0.1:{actual_port}")
                badge.setStyleSheet("padding: 0 8px; color: #555;")
                window.statusBar().addPermanentWidget(badge)
            except Exception:
                pass

            def _cleanup() -> None:
                if self._bridge_httpd is not None:
                    try:
                        self._bridge_httpd.shutdown()
                        self._bridge_httpd.server_close()
                    except Exception:
                        pass
                    self._bridge_httpd = None
                if self._bridge_file is not None:
                    self._bridge_file.unlink(missing_ok=True)
                    self._bridge_file = None

            app.aboutToQuit.connect(_cleanup)
            atexit.register(_cleanup)

            server_thread = threading.Thread(
                target=httpd.serve_forever,
                name="orange-live-bridge",
                daemon=True,
            )
            server_thread.start()
            return window

    return BridgeOMain().run(orange_argv)


if __name__ == "__main__":
    sys.exit(main_desktop())
