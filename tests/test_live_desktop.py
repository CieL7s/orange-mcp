"""End-to-end integration test for launching, attaching to, and controlling live Orange Desktop."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from orange_mcp.live_bridge import discover_instances


def test_live_orange_desktop_launch_attach_undo_and_popups(tmp_path: Path) -> None:
    csv_path = tmp_path / "live_iris.csv"
    csv_path.write_text("a,b,cls\n1.0,2.0,X\n3.0,4.0,Y\n5.0,6.0,X\n", encoding="utf-8")
    canvas_png = tmp_path / "live_canvas.png"
    table_png = tmp_path / "live_table.png"
    saved_ows = tmp_path / "live_desktop.ows"

    async def _run() -> None:
        params = StdioServerParameters(command=sys.executable, args=["-m", "orange_mcp"])
        launched_pid: int | None = None
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                try:
                    launch_res = await session.call_tool(
                        "orange_live_launch",
                        {"attach": True, "transfer_current_workflow": False, "wait_timeout": 90.0},
                    )
                    assert not launch_res.is_error, launch_res.content[0].text
                    launch_data = json.loads(launch_res.content[0].text)
                    assert launch_data["launched"] is True
                    assert launch_data["attached"] is True
                    launched_pid = int(launch_data["pid"])

                    inst_res = await session.call_tool("orange_live_list_instances", {})
                    inst_data = json.loads(inst_res.content[0].text)
                    assert any(i["pid"] == launched_pid and i["attached"] for i in inst_data["instances"])

                    front_res = await session.call_tool("orange_live_bring_to_front", {})
                    assert not front_res.is_error, front_res.content[0].text

                    n0 = await session.call_tool(
                        "orange_add_node",
                        {"widget_name_or_qname": "File", "settings": {"file_path": str(csv_path)}},
                    )
                    assert not n0.is_error, n0.content[0].text
                    n0_id = json.loads(n0.content[0].text)["node_id"]

                    n1 = await session.call_tool("orange_add_node", {"widget_name_or_qname": "Data Table"})
                    assert not n1.is_error, n1.content[0].text
                    n1_id = json.loads(n1.content[0].text)["node_id"]

                    conn = await session.call_tool(
                        "orange_connect_nodes",
                        {"source_node": n0_id, "target_node": n1_id},
                    )
                    assert not conn.is_error, conn.content[0].text

                    graph = json.loads((await session.call_tool("orange_get_workflow_graph", {})).content[0].text)
                    assert graph["desktop_window"] is True
                    assert graph["node_count"] == 2
                    assert graph["link_count"] == 1

                    # Open & close live widget popup window inside live desktop Orange
                    open_w = await session.call_tool("orange_live_open_widget", {"node_id_or_title": n1_id})
                    assert json.loads(open_w.content[0].text)["visible"] is True

                    cap_w = await session.call_tool(
                        "orange_capture_widget",
                        {"node_id_or_title": n1_id, "output_path": str(table_png)},
                    )
                    assert Path(json.loads(cap_w.content[0].text)["output_path"]).stat().st_size > 1000

                    close_w = await session.call_tool("orange_live_close_widget", {"node_id_or_title": n1_id})
                    assert json.loads(close_w.content[0].text)["visible"] is False

                    # Verify Undo / Redo works on live MainWindow undo stack
                    undo_res = json.loads((await session.call_tool("orange_live_undo", {})).content[0].text)
                    assert undo_res["undone"] is True
                    graph_after_undo = json.loads(
                        (await session.call_tool("orange_get_workflow_graph", {})).content[0].text
                    )
                    assert graph_after_undo["link_count"] == 0

                    redo_res = json.loads((await session.call_tool("orange_live_redo", {})).content[0].text)
                    assert redo_res["redone"] is True
                    graph_after_redo = json.loads(
                        (await session.call_tool("orange_get_workflow_graph", {})).content[0].text
                    )
                    assert graph_after_redo["link_count"] == 1

                    # Verify detach & re-attach keeps live desktop window state intact
                    det_res = json.loads((await session.call_tool("orange_live_detach", {})).content[0].text)
                    assert det_res["detached"] is True

                    att_res = await session.call_tool("orange_live_attach", {"pid_or_port": launched_pid})
                    assert not att_res.is_error, att_res.content[0].text
                    att_data = json.loads(att_res.content[0].text)
                    assert att_data["attached"] is True
                    assert att_data["node_count"] == 2

                    cap_c = await session.call_tool("orange_capture_canvas", {"output_path": str(canvas_png)})
                    assert Path(json.loads(cap_c.content[0].text)["output_path"]).stat().st_size > 1000

                    save_res = await session.call_tool("orange_save_workflow", {"output_path": str(saved_ows)})
                    assert not save_res.is_error and saved_ows.is_file()
                finally:
                    if launched_pid is not None:
                        try:
                            await session.call_tool("orange_live_attach", {"pid_or_port": launched_pid})
                        except Exception:
                            pass
                        try:
                            await session.call_tool("orange_live_close_app", {})
                        except Exception:
                            pass

    anyio.run(_run)
    # Allow brief moment for detached Qt window cleanup
    time.sleep(0.5)
    assert not any(discover_instances(cleanup_stale=True))
