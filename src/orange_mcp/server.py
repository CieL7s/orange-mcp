"""MCP server exposing the full Orange Data Mining platform and live Desktop bridge over stdio or HTTP."""

from __future__ import annotations

import argparse
import threading
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer

from . import catalog, core_engine
from .ows import inspect_ows, prepare_ows
from .runtime import OrangeRuntime

_runtime = OrangeRuntime()

mcp = MCPServer(
    name="orange-mcp",
    title="Orange Data Mining MCP",
    instructions=(
        "Full Orange Data Mining MCP server with live desktop interaction: launch or attach directly to "
        "an open Orange Data Mining Desktop window, discover all installed widgets and official add-ons, "
        "fetch built-in/online Orange datasets, build/edit/connect/save `.ows` workflows, inspect and "
        "configure any live Qt widget, read signals/tables, export native HTML reports and SVG/PDF/PNG plots, "
        "and run Orange's headless Python ML/preprocessing/unsupervised engine."
    ),
)


# ----------------------------------------------------------------------
# Live Orange Desktop Interaction Tools (Launch, Attach, Focus, Popups, Undo)
# ----------------------------------------------------------------------
@mcp.tool()
def orange_live_list_instances() -> dict[str, Any]:
    """Discover all running live Orange Desktop windows hosting an MCP bridge."""
    return _runtime.live_list_instances()


@mcp.tool()
def orange_live_launch(
    ows_path: str | None = None,
    attach: bool = True,
    transfer_current_workflow: bool = True,
    show_welcome: bool = False,
    wait_timeout: float = 90.0,
) -> dict[str, Any]:
    """Launch a visible Orange Desktop GUI window and automatically attach MCP control to it."""
    return _runtime.live_launch(
        ows_path=ows_path,
        attach=attach,
        transfer_current_workflow=transfer_current_workflow,
        show_welcome=show_welcome,
        wait_timeout=wait_timeout,
    )


@mcp.tool()
def orange_live_attach(pid_or_port: int | None = None) -> dict[str, Any]:
    """Attach MCP workflow tools into an already-open live Orange Desktop window."""
    return _runtime.live_attach(pid_or_port=pid_or_port)


@mcp.tool()
def orange_live_detach() -> dict[str, Any]:
    """Detach from the live Orange Desktop window without closing it."""
    return _runtime.live_detach()


@mcp.tool()
def orange_live_bring_to_front() -> dict[str, Any]:
    """Raise and focus the attached live Orange Desktop window on screen."""
    return _runtime.live_bring_to_front()


@mcp.tool()
def orange_live_open_widget(
    node_id_or_title: str,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, Any]:
    """Open and focus a widget's interactive GUI window (equivalent to double-clicking it on canvas)."""
    return _runtime.live_open_widget(node_id_or_title, width=width, height=height)


@mcp.tool()
def orange_live_close_widget(node_id_or_title: str) -> dict[str, Any]:
    """Hide a widget's interactive GUI window without removing the node from the workflow."""
    return _runtime.live_close_widget(node_id_or_title)


@mcp.tool()
def orange_live_undo() -> dict[str, Any]:
    """Trigger Undo on the attached live Orange Desktop canvas stack."""
    return _runtime.live_undo()


@mcp.tool()
def orange_live_redo() -> dict[str, Any]:
    """Trigger Redo on the attached live Orange Desktop canvas stack."""
    return _runtime.live_redo()


@mcp.tool()
def orange_live_close_app() -> dict[str, Any]:
    """Close the attached live Orange Desktop application window cleanly and detach."""
    return _runtime.live_close_app()


# ----------------------------------------------------------------------
# Environment, Catalog, Datasets & Add-ons
# ----------------------------------------------------------------------
@mcp.tool()
def orange_environment_info() -> dict[str, Any]:
    """Return installed Python, Orange3, Qt, all add-ons, and active/live workflow metadata."""
    return _runtime.environment_info()


@mcp.tool()
def orange_list_categories(refresh_registry: bool = False) -> dict[str, Any]:
    """List every widget category and widget count registered in Orange (core + add-ons)."""
    reg = _runtime.run_on_qt(_runtime.ensure_registry, force_refresh=refresh_registry)
    return catalog.list_categories(reg)


@mcp.tool()
def orange_search_widgets(
    query: str | None = None,
    category: str | None = None,
    input_type: str | None = None,
    output_type: str | None = None,
    limit: int = 80,
) -> dict[str, Any]:
    """Search the entire Orange widget catalog by keyword, category, or channel signal type."""
    reg = _runtime.run_on_qt(_runtime.ensure_registry)
    return catalog.search_widgets(
        reg,
        query=query,
        category=category,
        input_type=input_type,
        output_type=output_type,
        limit=limit,
    )


@mcp.tool()
def orange_describe_widget(
    widget_name_or_qname: str,
    include_settings_schema: bool = True,
    include_source: bool = False,
) -> dict[str, Any]:
    """Inspect a widget's inputs, outputs, settings schema, defaults, docstring, and plot writers."""
    reg = _runtime.run_on_qt(_runtime.ensure_registry)
    return catalog.describe_widget(
        reg,
        widget_name_or_qname,
        include_settings_schema=include_settings_schema,
        include_source=include_source,
    )


@mcp.tool()
def orange_list_datasets(
    include_remote: bool = False,
    search: str | None = None,
    language: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List built-in Orange datasets, cached datasets, and optionally datasets.biolab.si."""
    return catalog.list_datasets(
        include_remote=include_remote,
        search=search,
        language=language,
        limit=limit,
    )


@mcp.tool()
def orange_fetch_dataset(
    name_or_id: str,
    output_path: str | None = None,
    export_format: str = "tab",
    sample_rows: int = 5,
) -> dict[str, Any]:
    """Load or download a built-in/online Orange dataset, optionally export it, and summarize it."""
    return catalog.fetch_dataset(
        name_or_id,
        output_path=output_path,
        export_format=export_format,
        sample_rows=sample_rows,
    )


@mcp.tool()
def orange_list_addons(include_official_registry: bool = True) -> dict[str, Any]:
    """List installed Orange add-on packages and compare with biolab's official add-on registry."""
    return catalog.list_addons(include_official_registry=include_official_registry)


@mcp.tool()
def orange_install_addon(
    package_names: list[str],
    allow_official_only: bool = True,
) -> dict[str, Any]:
    """Install one or more official Orange add-on packages and invalidate the widget registry cache."""
    return catalog.install_addon(
        package_names,
        allow_official_only=allow_official_only,
        on_installed=lambda: _runtime.run_on_qt(_runtime.invalidate_registry),
    )


# ----------------------------------------------------------------------
# Static `.ows` Inspection & Patching
# ----------------------------------------------------------------------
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


# ----------------------------------------------------------------------
# Workflow Studio & Controls (routes seamlessly to attached Live Desktop or local Qt)
# ----------------------------------------------------------------------
@mcp.tool()
def orange_create_workflow(
    title: str = "",
    description: str = "",
    basedir: str | None = None,
) -> dict[str, Any]:
    """Create a brand-new empty Orange workflow ready for adding widgets and links."""
    return _runtime.create_workflow(title=title, description=description, basedir=basedir)


@mcp.tool()
def orange_open_workflow(
    ows_path: str,
    basedir: str | None = None,
    wait_timeout: float = 90.0,
    auto_commit_manual_nodes: bool = True,
) -> dict[str, Any]:
    """Load and execute an `.ows` workflow inside Orange Canvas and wait for all widgets to settle."""
    return _runtime.open_workflow(
        ows_path,
        basedir=basedir,
        wait_timeout=wait_timeout,
        auto_commit_manual_nodes=auto_commit_manual_nodes,
    )


@mcp.tool()
def orange_save_workflow(output_path: str, pretty: bool = True) -> dict[str, Any]:
    """Serialize the active workflow (including live widget settings and node positions) to `.ows`."""
    return _runtime.save_workflow(output_path, pretty=pretty)


@mcp.tool()
def orange_get_workflow_graph() -> dict[str, Any]:
    """Return full live graph topology, channels, positions, and execution status."""
    return _runtime.get_workflow_graph()


@mcp.tool()
def orange_add_node(
    widget_name_or_qname: str,
    title: str | None = None,
    position: list[float] | None = None,
    settings: dict[str, Any] | None = None,
    python_script: str | None = None,
    wait_timeout: float = 45.0,
) -> dict[str, Any]:
    """Instantiate any widget from the Orange catalog onto the active workflow canvas."""
    return _runtime.add_node(
        widget_name_or_qname,
        title=title,
        position=position,
        settings=settings,
        python_script=python_script,
        wait_timeout=wait_timeout,
    )


@mcp.tool()
def orange_remove_node(node_id_or_title: str) -> dict[str, Any]:
    """Remove a widget node and all attached links from the active workflow."""
    return _runtime.remove_node(node_id_or_title)


@mcp.tool()
def orange_connect_nodes(
    source_node: str,
    target_node: str,
    source_channel: str | None = None,
    target_channel: str | None = None,
    wait_timeout: float = 60.0,
) -> dict[str, Any]:
    """Connect two workflow nodes (auto-matching compatible channels when omitted) and propagate signals."""
    return _runtime.connect_nodes(
        source_node,
        target_node,
        source_channel=source_channel,
        target_channel=target_channel,
        wait_timeout=wait_timeout,
    )


@mcp.tool()
def orange_disconnect_nodes(
    source_node: str,
    target_node: str,
    source_channel: str | None = None,
    target_channel: str | None = None,
) -> dict[str, Any]:
    """Remove link(s) between two workflow nodes."""
    return _runtime.disconnect_nodes(
        source_node,
        target_node,
        source_channel=source_channel,
        target_channel=target_channel,
    )


@mcp.tool()
def orange_inspect_widget_controls(node_id_or_title: str) -> dict[str, Any]:
    """Introspect all live settings, Qt controls, action buttons, and plot writers on a widget."""
    return _runtime.inspect_widget_controls(node_id_or_title)


@mcp.tool()
def orange_configure_widget(
    node_id_or_title: str,
    settings: dict[str, Any] | None = None,
    python_script: str | None = None,
    button_text: str | None = None,
    trigger_commit: bool = True,
    wait_timeout: float = 60.0,
) -> dict[str, Any]:
    """Configure any widget setting, file path, Python Script code, or UI button live and commit."""
    return _runtime.configure_widget(
        node_id_or_title,
        settings=settings,
        python_script=python_script,
        button_text=button_text,
        trigger_commit=trigger_commit,
        wait_timeout=wait_timeout,
    )


@mcp.tool()
def orange_close_workflow() -> dict[str, Any]:
    """Clear/close the active workflow (keeps attached live Orange Desktop window open on a blank canvas)."""
    return _runtime.close_workflow()


# ----------------------------------------------------------------------
# Universal Signals, Data Inspection, Reports & Visual/Vector Export
# ----------------------------------------------------------------------
@mcp.tool()
def orange_list_widgets() -> dict[str, Any]:
    """List all widgets in the active Orange workflow with their execution messages."""
    return _runtime.list_widgets()


@mcp.tool()
def orange_get_widget_summary(node_id_or_title: str, sample_rows: int = 5) -> dict[str, Any]:
    """Extract structured metrics, tables, confusion matrices, or native report summaries from any widget."""
    return _runtime.get_widget_summary(node_id_or_title, sample_rows=sample_rows)


@mcp.tool()
def orange_inspect_widget_signals(node_id_or_title: str) -> dict[str, Any]:
    """Inspect active incoming/outgoing signal payloads on all links connected to a node."""
    return _runtime.inspect_widget_signals(node_id_or_title)


@mcp.tool()
def orange_read_widget_table(
    node_id_or_title: str,
    channel: str | None = None,
    offset: int = 0,
    limit: int = 50,
    columns: list[str] | None = None,
    direction: str = "output",
) -> dict[str, Any]:
    """Read paginated rows from any widget's live output or input ``Table`` / ``Corpus``."""
    return _runtime.read_widget_table(
        node_id_or_title,
        channel=channel,
        offset=offset,
        limit=limit,
        columns=columns,
        direction=direction,
    )


@mcp.tool()
def orange_export_widget_data(
    node_id_or_title: str,
    output_path: str,
    channel: str | None = None,
) -> dict[str, Any]:
    """Export a widget's live ``Table``/``Corpus`` (.tab/.csv/.xlsx), ``DistMatrix`` (.dst), or ``Model`` (.pkcls)."""
    return _runtime.export_widget_data(
        node_id_or_title,
        output_path,
        channel=channel,
    )


@mcp.tool()
def orange_get_widget_report(
    node_id_or_title: str,
    save_html_path: str | None = None,
) -> dict[str, Any]:
    """Generate Orange's native HTML report (``create_report_html``) for any widget."""
    return _runtime.get_widget_report(node_id_or_title, save_html_path=save_html_path)


@mcp.tool()
def orange_build_workflow_report(
    output_html_path: str,
    node_ids: list[str] | None = None,
    include_canvas: bool = True,
) -> dict[str, Any]:
    """Compile a multi-widget native Orange HTML report including the workflow diagram."""
    return _runtime.build_workflow_report(
        output_html_path,
        node_ids=node_ids,
        include_canvas=include_canvas,
    )


@mcp.tool()
def orange_export_widget_plot(
    node_id_or_title: str,
    output_path: str,
    fmt: str = "auto",
    width: int = 1080,
    height: int = 700,
) -> dict[str, Any]:
    """Export any visualization widget via Orange's native ``graph_writers`` (SVG/PDF/PNG/Matplotlib) or Qt."""
    return _runtime.export_widget_plot(
        node_id_or_title,
        output_path,
        fmt=fmt,
        width=width,
        height=height,
    )


@mcp.tool()
def orange_capture_canvas(
    output_path: str,
    scale: float = 2.0,
    clear_selection: bool = True,
) -> dict[str, Any]:
    """Render the active Orange workflow canvas diagram to a high-DPI PNG image."""
    return _runtime.capture_canvas(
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
    return _runtime.capture_widget(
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
    """Batch-capture the Orange workflow canvas and multiple widgets into ``output_dir``."""
    return _runtime.capture_all_widgets(
        output_dir,
        include_canvas=include_canvas,
        node_ids=node_ids,
        width=width,
        height=height,
    )


# ----------------------------------------------------------------------
# Direct Headless Orange Python Engine
# ----------------------------------------------------------------------
@mcp.tool()
def orange_core_inspect_dataset(
    source: str,
    sample_rows: int = 10,
    compute_stats: bool = True,
) -> dict[str, Any]:
    """Load any local dataset file or built-in dataset via Orange3 and compute domain & column stats."""
    return core_engine.inspect_dataset(
        source,
        sample_rows=sample_rows,
        compute_stats=compute_stats,
    )


@mcp.tool()
def orange_core_preprocess_data(
    source: str,
    steps: list[str | dict[str, Any]],
    output_path: str | None = None,
    sample_rows: int = 5,
) -> dict[str, Any]:
    """Apply ``Orange.preprocess`` transformations (impute, continuize, normalize, discretize, PCA, etc.)."""
    return core_engine.preprocess_dataset(
        source,
        steps=steps,
        output_path=output_path,
        sample_rows=sample_rows,
    )


@mcp.tool()
def orange_core_unsupervised(
    source: str,
    method: str,
    params: dict[str, Any] | None = None,
    output_path: str | None = None,
    sample_rows: int = 10,
) -> dict[str, Any]:
    """Run Orange projection (pca/tsne/mds), clustering (kmeans/dbscan/hierarchical/louvain), or distance metrics."""
    return core_engine.run_unsupervised(
        source,
        method=method,
        params=params,
        output_path=output_path,
        sample_rows=sample_rows,
    )


@mcp.tool()
def orange_core_evaluate_models(
    source: str,
    learners: list[str | dict[str, Any]],
    sampling: str = "cross_validation",
    cv_folds: int = 5,
    train_size: float = 0.66,
    repeats: int = 10,
    stratified: bool = True,
    test_source: str | None = None,
) -> dict[str, Any]:
    """Train & evaluate Orange classifiers or regressors headlessly via ``Orange.evaluation``."""
    return core_engine.evaluate_models(
        source,
        learners=learners,
        sampling=sampling,
        cv_folds=cv_folds,
        train_size=train_size,
        repeats=repeats,
        stratified=stratified,
        test_source=test_source,
    )


@mcp.tool()
def orange_core_run_python(
    code: str,
    source: str | None = None,
    sample_rows: int = 10,
) -> dict[str, Any]:
    """Execute scripted Python using Orange3 (`Orange`, `Table`, `Domain`, `np`, `data`) headlessly."""
    return core_engine.run_orange_python(
        code,
        source=source,
        sample_rows=sample_rows,
    )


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
                _runtime.shutdown_local()
            except Exception:
                pass
            _runtime.quit_qt()

    worker = threading.Thread(target=_run_mcp, name="orange-mcp-transport", daemon=True)
    worker.start()
    app.exec_()
    worker.join(timeout=5.0)
    if errors:
        raise errors[0]
