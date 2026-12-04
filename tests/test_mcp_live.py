"""End-to-end integration tests for the `orange-mcp` server over stdio."""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _build_minimal_live_ows(ows_path: Path, data_csv: Path) -> None:
    from orangecanvas.scheme.readwrite import dumps
    from orangewidget.utils.filedialogs import RecentPath

    root = ET.Element("scheme", {"version": "2.0", "title": "Mini Iris", "description": ""})
    nodes = ET.SubElement(root, "nodes")
    ET.SubElement(
        nodes,
        "node",
        {
            "id": "0",
            "name": "File",
            "qualified_name": "Orange.widgets.data.owfile.OWFile",
            "project_name": "Orange3",
            "version": "",
            "title": "File",
            "position": "(50, 100)",
        },
    )
    ET.SubElement(
        nodes,
        "node",
        {
            "id": "1",
            "name": "Data Table",
            "qualified_name": "Orange.widgets.data.owtable.OWTable",
            "project_name": "Orange3",
            "version": "",
            "title": "Data Table",
            "position": "(260, 100)",
        },
    )
    links = ET.SubElement(root, "links")
    ET.SubElement(
        links,
        "link",
        {
            "id": "0",
            "source_node_id": "0",
            "sink_node_id": "1",
            "source_channel": "Data",
            "sink_channel": "Data",
            "enabled": "true",
        },
    )
    props = ET.SubElement(root, "node_properties")
    rp = RecentPath.create(str(data_csv), [("basedir", str(ows_path.parent))])
    encoded, fmt = dumps({"active_path": rp, "recent_paths": [rp]}, format="pickle")
    p0 = ET.SubElement(props, "properties", {"node_id": "0", "format": fmt})
    p0.text = encoded
    ET.ElementTree(root).write(ows_path, encoding="utf-8", xml_declaration=True)


def test_mcp_stdio_roundtrip_and_studio_authoring(tmp_path: Path) -> None:
    csv_path = tmp_path / "mini.csv"
    csv_path.write_text("f1,f2,label\n1.0,2.0,A\n3.0,4.0,B\n5.0,6.0,A\n2.0,1.0,B\n", encoding="utf-8")

    ows_path = tmp_path / "mini.ows"
    _build_minimal_live_ows(ows_path, csv_path)
    canvas_png = tmp_path / "canvas.png"
    table_png = tmp_path / "table.png"
    built_ows = tmp_path / "studio_built.ows"
    plot_svg = tmp_path / "scatter.svg"
    report_html = tmp_path / "workflow_report.html"
    exported_csv = tmp_path / "exported_pca.csv"

    async def _run() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "orange_mcp"],
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                # 1. Verify full v0.2 tool surface is registered
                tools_res = await session.list_tools()
                tool_names = {t.name for t in tools_res.tools}
                for expected in (
                    "orange_list_categories",
                    "orange_search_widgets",
                    "orange_describe_widget",
                    "orange_create_workflow",
                    "orange_add_node",
                    "orange_connect_nodes",
                    "orange_configure_widget",
                    "orange_inspect_widget_controls",
                    "orange_inspect_widget_signals",
                    "orange_read_widget_table",
                    "orange_export_widget_plot",
                    "orange_build_workflow_report",
                    "orange_save_workflow",
                    "orange_core_evaluate_models",
                ):
                    assert expected in tool_names

                # 2. Catalog & Schema Discovery
                cats_res = await session.call_tool("orange_list_categories", {})
                assert not cats_res.is_error, cats_res.content[0].text
                cats_data = json.loads(cats_res.content[0].text)
                assert cats_data["total_widgets"] >= 100

                search_res = await session.call_tool("orange_search_widgets", {"query": "Scatter Plot"})
                search_data = json.loads(search_res.content[0].text)
                assert any(w["name"] == "Scatter Plot" for w in search_data["widgets"])

                desc_res = await session.call_tool("orange_describe_widget", {"widget_name_or_qname": "Scatter Plot"})
                desc_data = json.loads(desc_res.content[0].text)
                assert desc_data["supports_vector_graph_export"] is True
                assert ".svg" in desc_data["graph_export_extensions"]

                # 3. Existing `.ows` open, summary & capture
                open_res = await session.call_tool("orange_open_workflow", {"ows_path": str(ows_path)})
                assert not open_res.is_error, open_res.content[0].text
                open_data = json.loads(open_res.content[0].text)
                assert open_data["node_count"] == 2

                sum_res = await session.call_tool("orange_get_widget_summary", {"node_id_or_title": "Data Table"})
                sum_data = json.loads(sum_res.content[0].text)
                assert sum_data["row_count"] == 4

                c_res = await session.call_tool("orange_capture_canvas", {"output_path": str(canvas_png)})
                assert Path(json.loads(c_res.content[0].text)["output_path"]).stat().st_size > 1000

                w_res = await session.call_tool(
                    "orange_capture_widget",
                    {"node_id_or_title": "1", "output_path": str(table_png)},
                )
                assert Path(json.loads(w_res.content[0].text)["output_path"]).stat().st_size > 1000

                # 4. Studio workflow authoring from scratch: File -> PCA -> Scatter Plot & Data Table
                cr_res = await session.call_tool("orange_create_workflow", {"title": "Studio Test"})
                assert not cr_res.is_error

                n0 = await session.call_tool(
                    "orange_add_node",
                    {
                        "widget_name_or_qname": "File",
                        "title": "Input CSV",
                        "settings": {"file_path": str(csv_path)},
                    },
                )
                assert not n0.is_error, n0.content[0].text
                n0_id = json.loads(n0.content[0].text)["node_id"]

                n1 = await session.call_tool("orange_add_node", {"widget_name_or_qname": "PCA"})
                assert not n1.is_error, n1.content[0].text
                n1_id = json.loads(n1.content[0].text)["node_id"]

                n2 = await session.call_tool("orange_add_node", {"widget_name_or_qname": "Scatter Plot"})
                assert not n2.is_error, n2.content[0].text
                n2_id = json.loads(n2.content[0].text)["node_id"]

                conn1 = await session.call_tool("orange_connect_nodes", {"source_node": n0_id, "target_node": n1_id})
                assert not conn1.is_error, conn1.content[0].text
                conn2 = await session.call_tool("orange_connect_nodes", {"source_node": n1_id, "target_node": n2_id})
                assert not conn2.is_error, conn2.content[0].text

                ctrl_res = await session.call_tool("orange_inspect_widget_controls", {"node_id_or_title": n2_id})
                assert json.loads(ctrl_res.content[0].text)["supports_vector_graph_export"] is True

                sig_res = await session.call_tool("orange_inspect_widget_signals", {"node_id_or_title": n1_id})
                sig_data = json.loads(sig_res.content[0].text)
                assert sig_data["outgoing_links"][0]["signal"]["present"] is True

                tbl_res = await session.call_tool(
                    "orange_read_widget_table",
                    {"node_id_or_title": n1_id, "channel": "Transformed Data", "limit": 2},
                )
                tbl_data = json.loads(tbl_res.content[0].text)
                assert tbl_data["total_rows"] == 4
                assert len(tbl_data["rows"]) == 2

                exp_data = await session.call_tool(
                    "orange_export_widget_data",
                    {"node_id_or_title": n1_id, "output_path": str(exported_csv), "channel": "Transformed Data"},
                )
                assert not exp_data.is_error
                assert exported_csv.is_file()

                svg_res = await session.call_tool(
                    "orange_export_widget_plot",
                    {"node_id_or_title": n2_id, "output_path": str(plot_svg), "fmt": "svg"},
                )
                assert not svg_res.is_error, svg_res.content[0].text
                assert plot_svg.is_file() and plot_svg.stat().st_size > 200

                rep_res = await session.call_tool(
                    "orange_build_workflow_report",
                    {"output_html_path": str(report_html), "include_canvas": True},
                )
                assert not rep_res.is_error, rep_res.content[0].text
                assert report_html.is_file()

                save_res = await session.call_tool("orange_save_workflow", {"output_path": str(built_ows)})
                assert not save_res.is_error, save_res.content[0].text
                assert built_ows.is_file()

                await session.call_tool("orange_close_workflow", {})

    anyio.run(_run)
