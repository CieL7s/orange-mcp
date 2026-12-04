"""MCP server exposing Orange Data Mining workflow tools over stdio or Streamable HTTP."""

from __future__ import annotations

import argparse
import threading
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer

from .ows import inspect_ows, prepare_ows
from .runtime import OrangeRuntime

_runtime = OrangeRuntime()

mcp = MCPServer(
    name="orange-mcp",
    title="Orange Data Mining MCP",
    instructions=(
        "Inspect, patch file paths, execute, extract results, and capture screenshots "
        "from Orange Data Mining (.ows) workflows."
    ),
)


@mcp.tool()
def orange_environment_info() -> dict[str, Any]:
    """Return installed Python, Orange3, Orange3-Text, PyQt5, PyQtWebEngine, and add-on versions."""
    return _runtime.environment_info()


@mcp.tool()
def orange_inspect_ows(ows_path: str) -> dict[str, Any]:
    """Safely inspect an `.ows` workflow XML without executing pickle or Python Script nodes."""
    return inspect_ows(ows_path).to_dict()


@mcp.tool()
def orange_prepare_ows(
    source_path: str,
    output_path: str,
    file_overrides: dict[str, str] | None = None,
    enable_autocommit: bool = False,
) -> dict[str, Any]:
    """Create a patched copy of an `.ows` file with updated dataset/stopword paths."""
    return prepare_ows(
        source_path=source_path,
        output_path=output_path,
        file_overrides=file_overrides,
        enable_autocommit=enable_autocommit,
    )


@mcp.tool()
def orange_open_workflow(
    ows_path: str,
    basedir: str | None = None,
    wait_timeout: float = 90.0,
    auto_commit_manual_nodes: bool = True,
) -> dict[str, Any]:
    """Load and execute an `.ows` workflow inside Orange Canvas and wait for all widgets to settle."""
    return _runtime.run_on_qt(
        _runtime.open_workflow,
        ows_path,
        basedir=basedir,
        wait_timeout=wait_timeout,
        auto_commit_manual_nodes=auto_commit_manual_nodes,
    )


@mcp.tool()
def orange_list_widgets() -> dict[str, Any]:
    """List all widgets in the currently open Orange workflow with their execution messages."""
    return _runtime.run_on_qt(_runtime.list_widgets)


@mcp.tool()
def orange_get_widget_summary(node_id_or_title: str, sample_rows: int = 5) -> dict[str, Any]:
    """Extract structured metrics, tables, confusion matrices, or document samples from a widget."""
    return _runtime.run_on_qt(_runtime.get_widget_summary, node_id_or_title, sample_rows=sample_rows)


@mcp.tool()
def orange_capture_canvas(
    output_path: str,
    scale: float = 2.0,
    clear_selection: bool = True,
) -> dict[str, Any]:
    """Render the active Orange workflow canvas diagram to a high-DPI PNG image."""
    return _runtime.run_on_qt(
        _runtime.capture_canvas,
        output_path,
        scale=scale,
        clear_selection=clear_selection,
    )


@mcp.tool()
def orange_capture_widget(
    node_id_or_title: str,
    output_path: str,
    width: int = 1080,
    height: int = 700,
    dismiss_advice: bool = True,
    doc_index: int | None = None,
    learner_index: int | None = None,
) -> dict[str, Any]:
    """Capture a crisp PNG screenshot of a specific Orange widget's live GUI."""
    return _runtime.run_on_qt(
        _runtime.capture_widget,
        node_id_or_title,
        output_path,
        width=width,
        height=height,
        dismiss_advice=dismiss_advice,
        doc_index=doc_index,
        learner_index=learner_index,
    )


@mcp.tool()
def orange_capture_all_widgets(
    output_dir: str,
    include_canvas: bool = True,
    node_ids: list[str] | None = None,
    width: int = 1080,
    height: int = 700,
) -> dict[str, Any]:
    """Batch-capture the Orange workflow canvas and multiple widgets into `output_dir`."""
    return _runtime.run_on_qt(
        _runtime.capture_all_widgets,
        output_dir,
        include_canvas=include_canvas,
        node_ids=node_ids,
        width=width,
        height=height,
    )


@mcp.tool()
def orange_close_workflow() -> dict[str, Any]:
    """Close the currently open workflow and release its Qt windows."""
    return _runtime.run_on_qt(_runtime.close_workflow)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Orange Data Mining MCP server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP host (for streamable-http)")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (for streamable-http)")
    args = parser.parse_args(argv)

    # Keep QApplication on the main thread (required for PyQt5/QtWebEngine on Windows)
    # while the MCP transport loop runs on a background worker thread.
    app = _runtime.ensure_qt()
    errors: list[BaseException] = []

    def _run_mcp() -> None:
        try:
            if args.transport == "stdio":
                anyio.run(mcp.run_stdio_async)
            else:
                anyio.run(
                    lambda: mcp.run_streamable_http_async(
                        host=args.host,
                        port=args.port,
                    )
                )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            try:
                _runtime.run_on_qt(_runtime.close_workflow)
            except Exception:
                pass
            _runtime.quit_qt()

    worker = threading.Thread(target=_run_mcp, name="orange-mcp-transport", daemon=True)
    worker.start()
    app.exec_()
    worker.join(timeout=5.0)
    if errors:
        raise errors[0]
