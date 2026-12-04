# orange-mcp

An open-source **Model Context Protocol (MCP)** server for **Orange Data Mining** (`.ows` workflows).  
Inspect workflow topology and embedded scripts safely, patch missing dataset/stopword paths, run live Orange3 + PyQt5 widget pipelines, extract structured evaluation results, and capture high-DPI PNG screenshots of the Orange workflow canvas and every widget window (including `Orange3-Text` `Corpus Viewer` webviews, `Distributions`, `Test and Score`, and `Confusion Matrix`).

## Features

- **Safe Static Inspection (`orange_inspect_ows`)**: Parses `.ows` XML without executing `pickle.loads()` or Python Script widgets, reporting nodes, links, missing external file paths, and embedded `OWPythonScript` code for review.
- **Portable Workflow Patching (`orange_prepare_ows`)**: Remaps `File`, `Corpus`, and `Preprocess Text` (stopword/lexicon) paths in a new `.ows` copy and optionally enables `autocommit=True`.
- **Live Orange Canvas Execution (`orange_open_workflow`)**: Boots Orange3's `WidgetsScheme` + `SignalManager`, executes all widgets to completion, and tracks per-node errors/warnings.
- **Structured Output Extraction (`orange_get_widget_summary`)**: Reads row/feature counts, token/type statistics, distribution counts, `Test and Score` metrics, and `Confusion Matrix` tables directly from live Orange widgets.
- **High-DPI Canvas & Widget Screenshots (`orange_capture_canvas`, `orange_capture_widget`, `orange_capture_all_widgets`)**: Renders the workflow diagram via `SchemeEditWidget` and captures individual Orange widget windows (including Chromium-backed `OWCorpusViewer` webviews via `PyQtWebEngine`) with advice overlays cleanly hidden.

## Architecture

```text
MCP Client (Antigravity / Claude / Cursor)
        │  JSON-RPC over stdio or Streamable HTTP
        ▼
orange_mcp.server (Worker Thread / anyio)
        │  Qt.QueuedConnection + Future
        ▼
orange_mcp.runtime (Main Thread QApplication + Orange3 WidgetsScheme)
        ├── WidgetsSignalManager & OWWidget instances
        ├── SchemeEditWidget (Canvas high-DPI QImage renderer)
        └── QWidget.grab() + WebEngine loadFinished sync
```

> **Why QApplication stays on the main thread:** On Windows, PyQt5 + `QtWebEngineWidgets` require `QApplication` on the main thread. `orange-mcp` runs the Qt event loop on the main thread and hosts the MCP transport loop in a worker thread, dispatching every tool call cleanly onto the Qt thread.

## Installation

Python 3.11 or 3.12 is recommended (tested on Python 3.12 with `Orange3==3.41.0` and `Orange3-Text==1.17.0`).

Using [`uv`](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/CieL7s/orange-mcp.git
cd orange-mcp

uv venv --python 3.12 .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1

# Base Orange3 MCP server:
uv pip install -e ".[dev]"

# With Orange3-Text + PySastrawi (Indonesian text mining):
uv pip install -e ".[text,report,dev]"
```

## MCP Client Configuration

Example entry for Antigravity (`~/.gemini/config/mcp_config.json`), Claude Desktop, or Cursor (see [`configs/antigravity-mcp-config.example.json`](configs/antigravity-mcp-config.example.json)):

```json
{
  "mcpServers": {
    "orange-mcp": {
      "command": "C:/path/to/orange-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "orange_mcp"]
    }
  }
}
```

Or run directly over Streamable HTTP:

```bash
orange-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

## Available Tools

| Tool | Description |
| :--- | :--- |
| `orange_environment_info` | Check installed Python, Orange3, Orange3-Text, PyQt5, PyQtWebEngine, and add-on versions |
| `orange_inspect_ows` | Safely parse `.ows` XML to inspect nodes, links, missing files, and embedded Python scripts |
| `orange_prepare_ows` | Create a patched `.ows` copy with updated dataset/stopword paths and optional `autocommit` |
| `orange_open_workflow` | Load and run an `.ows` workflow in Orange3 and wait for signal propagation |
| `orange_list_widgets` | List every node in the active workflow along with processing state and messages |
| `orange_get_widget_summary` | Extract metrics, tables, distributions, predictions, and confusion matrices from a widget |
| `orange_capture_canvas` | Render the workflow node/link diagram to a high-DPI PNG |
| `orange_capture_widget` | Capture a crisp PNG of an individual Orange widget GUI window |
| `orange_capture_all_widgets` | Batch-capture the canvas and multiple widgets into a folder |
| `orange_close_workflow` | Close the open workflow and release Qt windows |

## Running Tests

```bash
pytest -v
```

- `tests/test_ows.py` tests static `.ows` inspection and path remapping without booting Qt.
- `tests/test_mcp_live.py` spawns `python -m orange_mcp` over stdio and exercises the full MCP tool round-trip on a temporary workflow.

## Security Note

`.ows` workflows can store pickled widget states and `Python Script` (`OWPythonScript`) code. Always inspect an unfamiliar `.ows` file with `orange_inspect_ows` (and review any returned `python_scripts`) before opening and executing it with `orange_open_workflow`.

## License

MIT — see [LICENSE](LICENSE).
