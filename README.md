# orange-mcp

A full-platform **Model Context Protocol (MCP)** server for **Orange Data Mining** (`biolab/orange3` & `orangedatamining.com`).  
Discover every installed widget and add-on, fetch built-in or online Orange datasets, build/edit/wire/configure `.ows` workflows from scratch, inspect live link signals and widget controls, generate Orange native HTML reports, export SVG/PDF/PNG/Matplotlib plots, capture high-DPI widget GUIs, and run headless `Orange.*` Python pipelines.

## What It Covers

| Layer | Capabilities |
| :--- | :--- |
| **1. Catalog, Datasets & Add-ons** | Dynamically discovers all registered widgets (`286` widgets across `25` categories with all `18` official add-ons installed), typed inputs/outputs, `SettingsHandler` schemas, built-in/cached/remote `datasets.biolab.si` datasets, and `orange.biolab.si/addons/list` add-on management. |
| **2. Live Workflow Studio** | Creates blank workflows, instantiates any widget on `WidgetsScheme`, auto-matches compatible `Output -> Input` channels via `orangecanvas.scheme.link`, disconnects/removes nodes, configures live widget settings & `Python Script` code, and serializes valid `.ows` files. |
| **3. Generic Introspection, Signals & Export** | Inspects live link payloads (`Table`, `Corpus`, `DistMatrix`, `Learner`, `Model`, `Results`), paginates tabular rows, exports `.csv`/`.tab`/`.xlsx`/`.dst`/`.pkcls`, generates native Orange `create_report_html()` reports, exports plots via `graph_writers` (`SVG`, `PDF`, `PNG`, Matplotlib `.py`), and captures Qt/`WebEngine` PNG screenshots. |
| **4. Static `.ows` Security & Patching** | Parses `.ows` XML safely without calling `pickle.loads()`, audits embedded `Python Script` nodes & missing dataset paths, and remaps paths cleanly. |
| **5. Direct Headless Orange Engine** | Runs `Orange.data`, `Orange.preprocess`, `Orange.distance`, `Orange.clustering`, `Orange.projection`, `Orange.classification`, `Orange.regression`, and `Orange.evaluation` directly in Python when GUI overhead isn't needed. |

## Architecture

```text
MCP Client (Antigravity / Claude / Cursor)
        │  JSON-RPC over stdio or Streamable HTTP
        ▼
orange_mcp.server (36 tools on Worker Thread / anyio)
   ├── pure Python: ows.py · core_engine.py · catalog.py
   │
   └── Qt.QueuedConnection + Future ──▶ Main Thread QApplication
                                           ├── QtWidgetRegistry (Core + 18 Add-ons)
                                           ├── WidgetsScheme + WidgetsSignalManager
                                           ├── SchemeEditWidget (High-DPI Canvas)
                                           ├── OWWidget controls / settings / reports
                                           └── graph_writers (SVG/PDF/PNG/.py) & grab()
```

> **Why `QApplication` stays on the main thread:** On Windows, PyQt5 and `QtWebEngineWidgets` require `QApplication` on the main thread. `orange-mcp` hosts the Qt event loop on the main thread and runs the MCP transport loop in a background thread, dispatching every Qt/workflow call cleanly over `Qt.QueuedConnection`.

## Installation

Python 3.11 or 3.12 is recommended (tested on Python 3.12 with `Orange3==3.41.0` and all `18` official add-ons).

Using [`uv`](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/CieL7s/orange-mcp.git
cd orange-mcp

uv venv --python 3.12 .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1

# Core Orange3 MCP server:
uv pip install -e ".[dev]"

# Core + Text Mining + PySastrawi:
uv pip install -e ".[text,report,dev]"

# Full Orange Data Mining suite (all compatible official add-ons):
uv pip install -e ".[all-addons,report,dev]"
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

## Available Tools (`36`)

### Catalog, Datasets & Add-ons
| Tool | Description |
| :--- | :--- |
| `orange_environment_info` | Installed Python, Orange3, Qt, all add-on versions, and active workflow info |
| `orange_list_categories` | List all registered widget categories and counts (`Core` + add-ons) |
| `orange_search_widgets` | Search widgets by keyword, category, input signal type, or output signal type |
| `orange_describe_widget` | Inspect inputs, outputs, `SettingsHandler` schema, docstring, and plot exporters |
| `orange_list_datasets` | List built-in Orange datasets, cached datasets, and `datasets.biolab.si` |
| `orange_fetch_dataset` | Load or download a built-in/online dataset, export to file, and summarize schema |
| `orange_list_addons` | Compare installed Orange add-on packages with `orange.biolab.si/addons/list` |
| `orange_install_addon` | Install official Orange add-on packages and refresh the widget registry cache |

### Static `.ows` Audit & Patching
| Tool | Description |
| :--- | :--- |
| `orange_inspect_ows` | Safely parse `.ows` XML without `pickle.loads()` to inspect nodes, links, missing files, and scripts |
| `orange_prepare_ows` | Create a patched `.ows` copy with updated dataset/stopword paths and optional `autocommit` |

### Live Workflow Studio & Generic Widget Control
| Tool | Description |
| :--- | :--- |
| `orange_create_workflow` | Start a new empty Orange workflow (`WidgetsScheme`) |
| `orange_open_workflow` | Load and run an existing `.ows` workflow and wait for signal propagation |
| `orange_save_workflow` | Sync all live widget properties and save the active workflow to `.ows` |
| `orange_get_workflow_graph` | Inspect live nodes, positions, links, channels, and signal status |
| `orange_add_node` | Add any registered widget onto the canvas and optionally configure it |
| `orange_remove_node` | Remove a node and its attached links |
| `orange_connect_nodes` | Connect nodes with explicit channels or automatic signal-type matching |
| `orange_disconnect_nodes` | Remove link(s) between two workflow nodes |
| `orange_inspect_widget_controls` | Introspect all live settings, Qt controls, combo choices, buttons, and writers |
| `orange_configure_widget` | Set any setting, file path, `Python Script` code, or click a Qt button and commit |
| `orange_close_workflow` | Close the active workflow and release Qt windows |

### Universal Signals, Data, Reports & Export
| Tool | Description |
| :--- | :--- |
| `orange_list_widgets` | List every node in the active workflow with execution status & messages |
| `orange_get_widget_summary` | Extract metrics, tables, confusion matrices, or native report summaries |
| `orange_inspect_widget_signals` | Inspect active incoming/outgoing signal payloads on every link |
| `orange_read_widget_table` | Paginate actual rows from any widget's live `Table` / `Corpus` |
| `orange_export_widget_data` | Export live `Table`/`Corpus` (`.tab`/`.csv`/`.xlsx`), `DistMatrix` (`.dst`), or `Model` (`.pkcls`) |
| `orange_get_widget_report` | Run Orange's native `create_report_html()` on any widget |
| `orange_build_workflow_report` | Compile a standalone HTML report combining canvas PNG + multi-widget reports |
| `orange_export_widget_plot` | Export native vector plots (`SVG`, `PDF`, `PNG`, Matplotlib `.py`) via `graph_writers` or Qt |
| `orange_capture_canvas` | Render the workflow canvas diagram to high-DPI PNG |
| `orange_capture_widget` | Capture a crisp PNG of any widget GUI (with `PyQtWebEngine` sync & overlay hiding) |
| `orange_capture_all_widgets` | Batch-capture the canvas and multiple widgets into a folder |

### Direct Headless Orange Python Engine
| Tool | Description |
| :--- | :--- |
| `orange_core_inspect_dataset` | Compute per-column domain types, missing counts, and summary stats |
| `orange_core_preprocess_data` | Run `Orange.preprocess` pipelines (`impute`, `continuize`, `normalize`, `discretize`, `project_pca`, etc.) |
| `orange_core_unsupervised` | Run projections (`pca`/`tsne`/`mds`), clustering (`kmeans`/`dbscan`/`hierarchical`/`louvain`), or distances |
| `orange_core_evaluate_models` | Evaluate classifiers or regressors via `Orange.evaluation` (`cross_validation`, `shuffle_split`, etc.) |
| `orange_core_run_python` | Run scripted Python with `Orange`, `Table`, `Domain`, `np`, and `data` preloaded |

## Running Tests

```bash
pytest -v
```

- `tests/test_ows.py` tests static `.ows` parsing and path remapping.
- `tests/test_core_engine.py` tests headless datasets, preprocessing, clustering/projection/distance, supervised evaluation, and scripted Python.
- `tests/test_mcp_live.py` runs real stdio MCP round-trips covering `.ows` loading/captures AND building a fresh workflow from scratch, configuring widgets, inspecting signals/tables, exporting SVG plots, building HTML reports, and saving `.ows`.

## Security Note

`.ows` workflows can store pickled widget states and `Python Script` (`OWPythonScript`) code, and `orange_core_run_python` / `orange_configure_widget(python_script=...)` run Python code inside the server environment. Always inspect unfamiliar `.ows` files with `orange_inspect_ows` before executing them with `orange_open_workflow`.

## License

MIT — see [LICENSE](LICENSE).
