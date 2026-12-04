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


def test_mcp_stdio_roundtrip(tmp_path: Path) -> None:
    csv_path = tmp_path / "mini.csv"
    csv_path.write_text("f1,f2,label\n1.0,2.0,A\n3.0,4.0,B\n5.0,6.0,A\n", encoding="utf-8")

    ows_path = tmp_path / "mini.ows"
    _build_minimal_live_ows(ows_path, csv_path)
    canvas_png = tmp_path / "canvas.png"
    table_png = tmp_path / "table.png"

    async def _run() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "orange_mcp"],
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                tools_res = await session.list_tools()
                tool_names = {t.name for t in tools_res.tools}
                assert "orange_open_workflow" in tool_names
                assert "orange_capture_canvas" in tool_names
                assert "orange_capture_widget" in tool_names

                env_res = await session.call_tool("orange_environment_info", {})
                env_data = json.loads(env_res.content[0].text)
                assert env_data["packages"]["Orange3"] is not None

                insp_res = await session.call_tool("orange_inspect_ows", {"ows_path": str(ows_path)})
                insp_data = json.loads(insp_res.content[0].text)
                assert len(insp_data["nodes"]) == 2

                open_res = await session.call_tool("orange_open_workflow", {"ows_path": str(ows_path)})
                open_data = json.loads(open_res.content[0].text)
                assert open_data["node_count"] == 2

                sum_res = await session.call_tool("orange_get_widget_summary", {"node_id_or_title": "Data Table"})
                sum_data = json.loads(sum_res.content[0].text)
                assert sum_data["row_count"] == 3

                c_res = await session.call_tool("orange_capture_canvas", {"output_path": str(canvas_png)})
                c_data = json.loads(c_res.content[0].text)
                assert Path(c_data["output_path"]).is_file()
                assert Path(c_data["output_path"]).stat().st_size > 1000

                w_res = await session.call_tool(
                    "orange_capture_widget",
                    {"node_id_or_title": "1", "output_path": str(table_png)},
                )
                w_data = json.loads(w_res.content[0].text)
                assert Path(w_data["output_path"]).is_file()
                assert Path(w_data["output_path"]).stat().st_size > 1000

                await session.call_tool("orange_close_workflow", {})

    anyio.run(_run)
