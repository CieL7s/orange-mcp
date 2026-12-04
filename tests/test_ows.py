"""Unit tests for pure-Python `.ows` inspection and path-patching utilities."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from orange_mcp.ows import inspect_ows, prepare_ows


def _write_sample_ows(path: Path, dataset_path: str, script_text: str = "out_data = in_data") -> None:
    root = ET.Element("scheme", {"version": "2.0", "title": "Sample Workflow", "description": "Test"})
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
            "title": "Dataset File",
            "position": "(10, 20)",
        },
    )
    ET.SubElement(
        nodes,
        "node",
        {
            "id": "1",
            "name": "Python Script",
            "qualified_name": "Orange.widgets.data.owpythonscript.OWPythonScript",
            "project_name": "Orange3",
            "version": "",
            "title": "Custom Script",
            "position": "(200, 20)",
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
    p0 = ET.SubElement(props, "properties", {"node_id": "0", "format": "literal"})
    p0.text = repr({"autocommit": False, "recent_files": [dataset_path]})
    p1 = ET.SubElement(props, "properties", {"node_id": "1", "format": "literal"})
    p1.text = repr({"autocommit": False, "scriptText": script_text})
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def test_inspect_ows_extracts_nodes_links_scripts_and_missing_files(tmp_path: Path) -> None:
    ows_file = tmp_path / "demo.ows"
    missing_csv = str(tmp_path / "does_not_exist.csv")
    _write_sample_ows(ows_file, missing_csv, script_text="out_data = in_data.copy()")

    # Add a literal path inside node 0 properties so missing file detection picks it up
    tree = ET.parse(ows_file)
    p0 = tree.find("./node_properties/properties[@node_id='0']")
    assert p0 is not None
    p0.text = repr(
        {
            "autocommit": False,
            "storedsettings": {"preprocessors": [("preprocess.filter", {"sw_path": missing_csv})]},
        }
    )
    tree.write(ows_file, encoding="utf-8", xml_declaration=True)

    summary = inspect_ows(ows_file)
    assert summary.title == "Sample Workflow"
    assert len(summary.nodes) == 2
    assert len(summary.links) == 1
    assert summary.nodes[0].autocommit is False
    assert summary.nodes[1].script_text == "out_data = in_data.copy()"
    assert len(summary.python_scripts) == 1
    assert len(summary.missing_files) == 1
    assert summary.missing_files[0]["path"] == missing_csv


def test_inspect_ows_raises_for_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        inspect_ows(tmp_path / "missing.ows")


def test_prepare_ows_updates_paths_and_autocommit(tmp_path: Path) -> None:
    src = tmp_path / "source.ows"
    dst = tmp_path / "prepared.ows"
    sw = tmp_path / "stopwords.txt"
    sw.write_text("dan\nyang\n", encoding="utf-8")

    _write_sample_ows(src, str(tmp_path / "old.csv"))
    tree = ET.parse(src)
    p0 = tree.find("./node_properties/properties[@node_id='0']")
    assert p0 is not None
    p0.text = repr(
        {
            "autocommit": False,
            "storedsettings": {"preprocessors": [("preprocess.filter", {"sw_path": "/missing/sw.txt"})]},
        }
    )
    tree.write(src, encoding="utf-8", xml_declaration=True)

    res = prepare_ows(
        source_path=src,
        output_path=dst,
        file_overrides={"0": str(sw)},
        enable_autocommit=True,
    )
    assert dst.is_file()
    assert len(res["updated_nodes"]) >= 1

    prepared = inspect_ows(dst)
    assert prepared.nodes[0].autocommit is True
    assert prepared.nodes[1].autocommit is True
    assert prepared.missing_files == []


def test_runtime_json_safe_handles_recent_path(tmp_path: Path) -> None:
    from orangewidget.utils.filedialogs import RecentPath
    from orange_mcp.runtime import OrangeRuntime

    rp = RecentPath.create(str(tmp_path / "sw.txt"), [])
    payload = {"sw_path": rp, "nested": [rp, {"x": 1}]}
    cleaned = OrangeRuntime._json_safe(payload)
    assert isinstance(cleaned["sw_path"], str)
    assert cleaned["nested"][1]["x"] == 1

