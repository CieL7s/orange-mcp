# orange-mcp

Read this documentation in [English](README.md) or [Bahasa Indonesia](README.id.md).

`orange-mcp` turns [Orange Data Mining](https://orangedatamining.com/) ([biolab/orange3](https://github.com/biolab/orange3)) into a Model Context Protocol (MCP) server with `47` callable tools over `stdio` or Streamable HTTP, plus live bi-directional control over an open Orange Desktop application window (`orange-live`).

Normally, an Orange workflow lives inside desktop windows driven by mouse clicks. An AI agent or automation script cannot inspect a pickled `.ows` file safely, wire widgets together, adjust live Qt controls, read intermediate signal tables, collaborate with a user inside the visible Orange canvas, or grab Chromium-rendered `Corpus Viewer` panes without writing custom glue code every time. `orange-mcp` exposes both headless automation and the open desktop GUI through one protocol: static `.ows` security auditing, dynamic registry discovery across core Orange and official add-ons, live desktop attachment with shared undo history, programmatic workflow authoring, Qt widget control, signal payload reading, native HTML reports, vector plot export, high-DPI screenshots, and direct Python execution.

---

## Why the Server Splits Threads and Bridges the Desktop GUI

On Windows, PyQt5 and `QtWebEngineWidgets` require `QApplication` to own the main OS thread, and `Qt.AA_ShareOpenGLContexts` must be set before `QApplication` initializes. Meanwhile, the MCP Python SDK (`mcp>=2.0.0`) runs an `anyio` async transport loop.

Because blocking the main thread prevents Qt paint events, WebEngine loading, and Orange's `WidgetsSignalManager` queue from draining, `orange-mcp` reverses the usual server layout in [`server.py`](src/orange_mcp/server.py) and adds an authenticated localhost bridge in [`live_bridge.py`](src/orange_mcp/live_bridge.py) when interacting with a visible Orange window:

1. `main()` initializes `QApplication` on the main thread and enters `app.exec_()`.
2. A background daemon thread (`orange-mcp-transport`) runs `anyio.run(mcp.run_stdio_async)` or `mcp.run_streamable_http_async(...)`.
3. Pure Python operations (`ows.py`, `catalog` dataset/add-on metadata, and `core_engine.py`) execute immediately without touching Qt.
4. Embedded Qt calls go through `_runtime.run_on_qt(...)` (`Qt.QueuedConnection` + `Future`) into an in-process [`SchemeSession`](src/orange_mcp/scheme_session.py).
5. When attached to a visible Orange Desktop window (`orange-live` / `python -m orange_mcp.live_bridge`), `_runtime._dispatch()` forwards workflow, control, signal, undo/redo, popup, and capture calls over localhost HTTP JSON-RPC (`127.0.0.1:<port>/rpc`, Bearer token auth, instance discovery via `~/.orange-mcp/instances/orange_<pid>.json`) into `BridgeOMain`, which dispatches onto the live `MainWindow`'s main Qt thread.

```text
MCP Client (Antigravity / Claude Desktop / Cursor / Python Client)
   │
   │  JSON-RPC over stdio or Streamable HTTP
   ▼
orange_mcp.server (Worker Thread / anyio)
   │
   ├── Fast Path (Pure Python, no GUI wait)
   │     ├── ows.py          -> XML + ast.literal_eval + pickletools opcode audit
   │     ├── catalog.py      -> built-in & remote datasets, PyPI official add-on feed
   │     └── core_engine.py  -> Orange.data, preprocess, distance, clustering, ML evaluation
   │
   └── Qt Dispatch Router (OrangeRuntime._dispatch)
         │
         ├── Embedded Mode (Qt.QueuedConnection -> local SchemeSession)
         │     └── headless WidgetsScheme + WidgetsSignalManager + offscreen Qt/WebEngine
         │
         └── Live Desktop Mode (Bearer HTTP JSON-RPC -> 127.0.0.1:<port>/rpc)
               ▼
         orange-live (Detached Orange.canvas.mainwindow.MainWindow Process)
               ├── Discovery Lockfile (~/.orange-mcp/instances/orange_<pid>.json)
               ├── SchemeEditWidget   (shared QUndoStack + live mouse/MCP node sync)
               ├── Live Qt Popups     (double-click equivalent via orange_live_open_widget)
               └── Live Signal/Plot/Capture (reads & exports what sits on screen)
```

---

## End-to-End Workflows

Rather than treating each tool in isolation, `orange-mcp` is organized around six practical ways you work with Orange.

### Flow 1: Audit, Patch, and Run an Existing `.ows` File Safely

Before executing an `.ows` file downloaded from a colleague or online repository, audit what it will actually do:

```text
orange_inspect_ows
   │  (reads XML + opcode-scans pickled properties; never calls pickle.loads())
   ├──► returns missing_files[] & python_scripts[]
   ▼
orange_prepare_ows
   │  (remaps broken local paths & optional autocommit=True into a new .ows copy)
   ▼
orange_open_workflow
   │  (boots WidgetsScheme, sets basedir, waits for signals & manual nodes to settle)
   ├──► orange_get_widget_summary / orange_read_widget_table
   └──► orange_capture_canvas / orange_capture_widget / orange_capture_all_widgets
```

1. Call `orange_inspect_ows(ows_path)` first. Orange saves node properties either as Python literals or base64-encoded pickles. `ows.py` decodes pickle payloads through `pickletools.genops()` (skipping `STACK_GLOBAL` module and class symbols) instead of `pickle.loads()`, so untrusted `.ows` files never instantiate arbitrary Python objects during inspection. You get back the node graph, every `OWPythonScript` code block, `autocommit` flags, and any referenced dataset or lexicon paths missing on disk.
2. Call `orange_prepare_ows(source_path, output_path, file_overrides=..., enable_autocommit=True)` to rewrite broken `RecentPath` structures or `Preprocess Text` filter paths (`sw_path`, `lx_path`) into a new `.ows` copy while leaving the original workflow intact.
3. Call `orange_open_workflow(ows_path, basedir=..., wait_timeout=90.0)` to load the scheme into Orange's `WidgetsScheme`, monitor `signal_manager.is_pending()` and widget `processingState` until all nodes settle, and optionally trigger `apply()` on nodes configured with `autocommit=False`.
4. Read metrics with `orange_get_widget_summary` (covering `Corpus Viewer`, `Corpus`, `Preprocess Text`, `Data Table`, `Bag of Words`, `File`, `Python Script`, `Distributions`, `Test and Score`, `Confusion Matrix`, `Predictions`, plus generic fallbacks) or render screenshots with `orange_capture_canvas` and `orange_capture_widget`. During widget capture, `OrangeRuntime` waits for Chromium `QWebEngineView.loadFinished` signals (required by `Orange3-Text`'s `Corpus Viewer`) and hides `MessageOverlayWidget` quick-tip banners right after `show()`.

### Flow 2: Explore Every Widget, Dataset, and Official Add-on

Orange's capabilities expand dramatically once official add-ons are present. Instead of hardcoding widget lists, `orange-mcp` inspects `QtWidgetRegistry`, `Orange/datasets`, `datasets.biolab.si`, and `https://orange.biolab.si/addons/list` live:

```text
orange_list_addons          -> see 18 official add-ons vs locally installed packages
orange_install_addon        -> install missing add-ons & clear cached registry
orange_list_categories      -> list all discovered categories (25 with full suite)
orange_search_widgets       -> filter 286+ widgets by keyword, category, or signal type
orange_describe_widget      -> inspect inputs, outputs, SettingsHandler keys & graph writers
orange_list_datasets / fetch -> browse built-in & online repositories, export .tab/.csv
```

With core `Orange3==3.41.0` and all `18` compatible official add-ons installed on Python 3.12 (`22` Orange packages total in `.venv`), `orange_list_categories` discovers `286` widgets across `25` categories:

- **Core Orange (`7` categories):** `Data` (12), `Transform` (25), `Visualize` (20), `Model` (20), `Evaluate` (9), `Unsupervised` (19), `Orange Obsolete` (2).
- **Official add-ons (`18` categories):** `Text Mining` (30), `Spectroscopy` (20), `Textable` (20), `Bioinformatics` (16), `Time Series` (15), `Network` (11), `Single Cell` (11), `Prototypes` (9), `Educational` (8), `Fairness` (7), `Survival Analysis` (7), `Geo` (6), `Explain` (5), `Image Analytics` (5), `Pumice` (4), `Associate` (2), `SNOM` (2), `World Happiness` (1).

### Flow 3: Build, Wire, and Save Workflows from Scratch (Workflow Studio)

When no `.ows` file exists yet, an agent can assemble a complete visual pipeline step by step and export an `.ows` file that opens identically in Orange Desktop:

```text
orange_create_workflow
   │
   ▼
orange_add_node (File / Corpus / Python Script / Learners / Plots / Add-on widgets)
   │  (assigns unique ID & auto-grid coordinates or explicit [x, y])
   ▼
orange_connect_nodes
   │  (resolves compatible Output -> Input channels via orangecanvas.scheme.link)
   ▼
orange_inspect_widget_controls ──► orange_configure_widget
   │  (read live Qt combos, bounds & SettingsHandler keys; mutate settings, scripts, buttons)
   ▼
orange_save_workflow
   │  (syncs live node properties & writes standard Orange v2.0 .ows XML)
```

- `orange_connect_nodes` calls `orangecanvas.scheme.link.possible_links()` and `compatible_channels()` to validate type compatibility before wiring. When `source_channel` and `target_channel` are omitted, it prefers default channels automatically.
- `orange_inspect_widget_controls` enumerates every key in `settingsHandler.known_settings`, inspects `widget.controls`, and scans Qt child controls (`QCheckBox`, `QRadioButton`, `QComboBox` including item options, `QSpinBox`, `QDoubleSpinBox`, `QSlider`, `QLineEdit`, `QPushButton`).
- `orange_configure_widget` applies flat or nested dotted settings (such as `graph.point_width`), loads local files on `OWFile` or `OWCorpus` when `file_path` is passed, updates and runs `OWPythonScript` code, clicks named Qt buttons (`"Apply"`, `"Reload"`, etc.), and triggers `unconditional_commit`, `apply`, or `commit.now()` before waiting for downstream propagation.

### Flow 4: Inspect Signals, Read Tables, Export Reports and Vector Plots

Every connection and visualization in an active workflow can be read back as structured data or publication files:

- `orange_inspect_widget_signals` inspects every incoming and outgoing `SchemeLink`, unwrapping Orange `LazyValue` payloads to report whether a `Table`, `Corpus`, `DistMatrix`, `Results`, `Learner`, or `Model` is active on that wire.
- `orange_read_widget_table` paginates live `Table` or `Corpus` instances on any input or output channel with `offset`, `limit`, and `columns` filtering.
- `orange_export_widget_data` writes live tables/corpora (`.tab`, `.csv`, `.tsv`, `.xlsx`), `DistMatrix` objects (`.dst`), or fitted `Model` objects (`.pkcls`).
- `orange_get_widget_report` invokes Orange's built-in `widget.create_report_html()` across any widget class, and `orange_build_workflow_report` combines a base64 canvas snapshot with multi-widget report HTML into one standalone document.
- `orange_export_widget_plot` checks `widget.graph_name` and `widget.graph_writers` (for widgets like `Scatter Plot`, `Distributions`, `Box Plot`, or `Heat Map`) to write native `.svg`, `.pdf`, `.png`, or reproducible Matplotlib `.py` files directly without modal dialogs, falling back cleanly to `QSvgGenerator`, `QPdfWriter`, or `QWidget.grab()` for widgets without graph writers.

### Flow 5: Run Headless Orange Pipelines (`orange_core_*`)

When a task needs statistics, preprocessing, clustering, or cross-validation scores without creating GUI widgets, the `orange_core_*` tools call Orange's Python API directly on the worker thread:

1. `orange_core_inspect_dataset`: loads a local file or built-in dataset (`"iris"`, `"housing"`, `"titanic"`, etc.) and returns domain roles plus per-column `min`, `max`, `mean`, `median`, `std`, missing counts, and discrete value counts.
2. `orange_core_preprocess_data`: executes `Orange.preprocess.PreprocessorList` chains (`impute`, `continuize`, `normalize` with SD or Span, `discretize`, `remove_constant`, `remove_nan_rows`, `remove_nan_columns`, `select_best_features`, `project_pca`, `randomize`) and optionally saves the transformed table.
3. `orange_core_unsupervised`: runs projections (`pca`, `tsne`, `mds`, `isomap`, `lda`, `truncated_svd`, `sparse_pca`), clusterers (`kmeans`, `dbscan`, `hierarchical`, `louvain` with cluster counts and silhouette score), or distance matrices (`euclidean`, `manhattan`, `cosine`, `pearson`, `spearman`, `jaccard`, `hamming`, `mahalanobis`).
4. `orange_core_evaluate_models`: evaluates any combination of `Orange.modelling`, `Orange.classification`, or `Orange.regression` learners using `CrossValidation`, `ShuffleSplit`, `LeaveOneOut`, `TestOnTrainingData`, or `TestOnTestData`, returning classification (`CA`, `AUC`, `F1`, `Prec`, `Recall`, `MCC`, `LogLoss`) or regression (`MSE`, `RMSE`, `MAE`, `R2`, `SMAPE`) scores.
5. `orange_core_run_python`: executes a Python snippet with `Orange`, `Table`, `Domain`, `np`, and optional loaded `data` pre-bound, capturing `stdout`, JSON-safe `result`, and optional `out_data` table summaries.

### Flow 6: Drive the Live Orange Desktop Window Together (`orange_live_*`)

Instead of staying headless, an MCP client can launch or attach to a real interactive Orange Data Mining Desktop window on your screen so humans and AI edit the same workflow side by side:

```text
orange-live CLI  OR  orange_live_launch
   │  (boots Orange.canvas MainWindow + localhost Bearer JSON-RPC server)
   ▼
orange_live_list_instances ──► orange_live_attach
   │  (routes add_node, connect_nodes, configure_widget, capture_* to MainWindow)
   ├──► Human edits canvas with mouse  <──►  MCP edits via SchemeEditWidget
   │      (node map dynamically re-syncs; both share one QUndoStack)
   ├──► orange_live_open_widget / orange_live_close_widget  (show/hide widget popups)
   ├──► orange_live_undo / orange_live_redo                 (step canvas Undo/Redo stack)
   └──► orange_live_detach  (desktop stays open)  OR  orange_live_close_app (quit window)
```

1. Start an interactive window directly from the terminal with `orange-live` (`python -m orange_mcp.live_bridge`), or ask the AI client to open one with `orange_live_launch(attach=True)`. If you already built a workflow in embedded mode, `transfer_current_workflow=True` saves a handoff `.ows` file and opens it inside the visible window automatically.
2. When multiple windows are open, `orange_live_list_instances` checks active processes and `~/.orange-mcp/instances/orange_<pid>.json` lockfiles, pruning stale PIDs before returning live ports and window titles. Call `orange_live_attach(pid_or_port=...)` to bind MCP commands to a specific window.
3. Because [`SchemeSession`](src/orange_mcp/scheme_session.py) operates through `CanvasMainWindow.current_document()` (`SchemeEditWidget`) and runs `_sync_node_map()` on each call, any node you drag or wire by hand is immediately visible to `orange_get_workflow_graph`, and every `orange_add_node`, `orange_remove_node`, `orange_connect_nodes`, or `orange_disconnect_nodes` call goes onto Orange's native `QUndoStack` (`orange_live_undo` / `orange_live_redo`).
4. Double-click equivalents are also exposed: `orange_live_open_widget` brings a widget's live Qt popup onto the screen (`widget.show()`, `raise_()`, `activateWindow()`), while `orange_live_close_widget` hides it without deleting the node.
5. Closing the MCP client triggers `shutdown_local()`, leaving detached Orange Desktop windows running safely on screen until you either close them manually or call `orange_live_close_app`.

### Walkthrough: Chaining Calls in One Session

Here is how those calls flow together when an MCP client builds an analysis from a raw CSV file (`mini.csv`) without touching the desktop UI:

1. Start a blank scheme with `orange_create_workflow({"title": "Iris PCA"})`.
2. Add nodes: `orange_add_node({"widget_name_or_qname": "File", "settings": {"file_path": "mini.csv"}})`, then `orange_add_node({"widget_name_or_qname": "PCA"})`, then `orange_add_node({"widget_name_or_qname": "Scatter Plot"})`. Each call returns a `node_id` (`"0"`, `"1"`, `"2"`).
3. Wire them with `orange_connect_nodes({"source_node": "0", "target_node": "1"})` and `orange_connect_nodes({"source_node": "1", "target_node": "2"})`. Orange automatically binds `Data -> Data` on the first link and `Transformed Data -> Data` on the second.
4. Inspect and read results: call `orange_inspect_widget_signals({"node_id_or_title": "1"})` to verify active link payloads, then `orange_read_widget_table({"node_id_or_title": "1", "channel": "Transformed Data", "limit": 10})` to read computed PCA coordinates.
5. Export deliverables: call `orange_export_widget_plot({"node_id_or_title": "2", "output_path": "scatter.svg", "fmt": "svg"})` for the vector chart, `orange_build_workflow_report({"output_html_path": "report.html", "include_canvas": true})` for the HTML summary, and `orange_save_workflow({"output_path": "pca_pipeline.ows"})` to keep the `.ows` file for Orange Desktop.

---

## Installation

`orange-mcp` supports Python `3.11` and `3.12` (tested on Windows 11 with Python `3.12.16`, `Orange3==3.41.0`, `PyQt5==5.15.11`, and `PyQtWebEngine==5.15.7`).

Using [`uv`](https://docs.astral.sh/uv/):

```powershell
git clone https://github.com/CieL7s/orange-mcp.git
cd orange-mcp

uv venv --python 3.12 .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

# 1. Core Orange3 server + tests:
uv pip install -e ".[dev]"

# 2. Core + Indonesian/general text mining (Orange3-Text, Textable, PySastrawi):
uv pip install -e ".[text,report,dev]"

# 3. Full suite (all compatible official add-ons + report/Excel helpers + tests):
uv pip install -e ".[all-addons,report,dev]"
```

Optional extras defined in [`pyproject.toml`](pyproject.toml):
- `text`: `Orange3-Text`, `Orange3-Textable`, `PySastrawi`
- `analytics`: `Orange3-Associate`, `Orange3-Explain`, `Orange3-Fairness`, `Orange3-Network`, `Orange3-Timeseries`, `Orange3-Survival-Analysis`, `Orange3-Geo`, `Orange3-Educational`, `Orange3-Prototypes`, `Orange3-WorldHappiness`, `Orange3-Pumice`
- `vision`: `Orange3-ImageAnalytics`
- `science`: `Orange3-Bioinformatics`, `Orange3-SingleCell`, `Orange-Spectroscopy`, `Orange-SNOM`
- `all-addons`: combines `text`, `analytics`, `vision`, and `science`
- `report`: `reportlab`, `openpyxl`

---

## Client Configuration

### Antigravity / Claude Desktop / Cursor (`stdio`)

See [`configs/antigravity-mcp-config.example.json`](configs/antigravity-mcp-config.example.json). Point `command` directly to the `.venv` Python executable:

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

### Interactive Desktop Window (`orange-live`)

Launch a standalone Orange Desktop window pre-loaded with the authenticated MCP bridge so any MCP session can discover and attach to it:

```powershell
.venv\Scripts\orange-live.exe
# Or:
.venv\Scripts\python.exe -m orange_mcp.live_bridge
```

### Streamable HTTP

```bash
orange-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

---

## Complete Tool Reference (`47` Tools)

### Live Orange Desktop Window Control (`10`)

| Tool | Key Arguments | Purpose |
| :--- | :--- | :--- |
| `orange_live_list_instances` | none | Discover all running live Orange Desktop windows hosting an MCP bridge |
| `orange_live_launch` | `ows_path`, `attach=True`, `transfer_current_workflow=True`, `show_welcome=False`, `wait_timeout=90.0` | Launch a visible Orange Desktop GUI window and automatically attach MCP control to it |
| `orange_live_attach` | `pid_or_port` | Attach MCP workflow tools into an already-open live Orange Desktop window |
| `orange_live_detach` | none | Detach from the live Orange Desktop window without closing it |
| `orange_live_bring_to_front` | none | Raise and focus the attached live Orange Desktop window on screen |
| `orange_live_open_widget` | `node_id_or_title`, `width`, `height` | Open and focus a widget's interactive GUI window (same as double-clicking on canvas) |
| `orange_live_close_widget` | `node_id_or_title` | Hide a widget's interactive GUI window without removing the node from the workflow |
| `orange_live_undo` | none | Trigger Undo on the attached live Orange Desktop canvas stack |
| `orange_live_redo` | none | Trigger Redo on the attached live Orange Desktop canvas stack |
| `orange_live_close_app` | none | Close the attached live Orange Desktop application window cleanly and detach |

### Catalog, Datasets, and Add-ons (`8`)

| Tool | Key Arguments | Purpose |
| :--- | :--- | :--- |
| `orange_environment_info` | none | Return Python, Qt, Orange3, all installed add-on versions, and active/live workflow metadata |
| `orange_list_categories` | `refresh_registry=False` | List every widget category and widget count in the live registry |
| `orange_search_widgets` | `query`, `category`, `input_type`, `output_type`, `limit=80` | Filter registered widgets by keyword, category, or channel data types |
| `orange_describe_widget` | `widget_name_or_qname`, `include_settings_schema=True`, `include_source=False` | Return typed inputs/outputs, `SettingsHandler` keys, plot writers, docstring, and source path |
| `orange_list_datasets` | `include_remote=False`, `search`, `language`, `limit=100` | List built-in datasets, cached local files, and `datasets.biolab.si` |
| `orange_fetch_dataset` | `name_or_id`, `output_path`, `export_format="tab"`, `sample_rows=5` | Load or download a dataset, optionally export it, and return schema preview |
| `orange_list_addons` | `include_official_registry=True` | Compare installed Orange packages with `https://orange.biolab.si/addons/list` |
| `orange_install_addon` | `package_names`, `allow_official_only=True` | Install official Orange add-on packages and invalidate the widget registry cache |

### Static `.ows` Audit and Path Patching (`2`)

| Tool | Key Arguments | Purpose |
| :--- | :--- | :--- |
| `orange_inspect_ows` | `ows_path` | Parse `.ows` XML and pickle opcodes safely without unpickling; return nodes, links, missing files, and scripts |
| `orange_prepare_ows` | `source_path`, `output_path`, `file_overrides`, `enable_autocommit=False` | Remap file paths (`RecentPath`, `sw_path`, `lx_path`) and optionally toggle `autocommit` in a new `.ows` copy |

### Live Workflow Studio and Controls (`11`)

| Tool | Key Arguments | Purpose |
| :--- | :--- | :--- |
| `orange_create_workflow` | `title=""`, `description=""`, `basedir` | Initialize an empty `WidgetsScheme` ready for programmatic authoring |
| `orange_open_workflow` | `ows_path`, `basedir`, `wait_timeout=90.0`, `auto_commit_manual_nodes=True` | Load an existing `.ows` file, wait for signals, and trigger manual nodes |
| `orange_save_workflow` | `output_path`, `pretty=True` | Sync live widget properties (`sync_node_properties()`) and write valid v2.0 `.ows` XML |
| `orange_get_workflow_graph` | none | Return active nodes, coordinates, links, channel names, and signal activity flags |
| `orange_add_node` | `widget_name_or_qname`, `title`, `position`, `settings`, `python_script`, `wait_timeout=45.0` | Instantiate any widget from the registry onto the canvas |
| `orange_remove_node` | `node_id_or_title` | Remove a node and its attached links from the scheme |
| `orange_connect_nodes` | `source_node`, `target_node`, `source_channel`, `target_channel`, `wait_timeout=60.0` | Wire two nodes with explicit channels or automatic signal-type matching |
| `orange_disconnect_nodes` | `source_node`, `target_node`, `source_channel`, `target_channel` | Remove matching links between two nodes |
| `orange_inspect_widget_controls` | `node_id_or_title` | List live settings, `widget.controls`, Qt widget options/bounds, buttons, and plot writers |
| `orange_configure_widget` | `node_id_or_title`, `settings`, `python_script`, `button_text`, `trigger_commit=True`, `wait_timeout=60.0` | Update settings, file paths, or scripts live, click named buttons, and commit downstream |
| `orange_close_workflow` | none | Clear the active workflow (keeps an attached live Orange Desktop window open on a blank canvas) |

### Signals, Tabular Reads, Native Reports, and Visual Export (`11`)

| Tool | Key Arguments | Purpose |
| :--- | :--- | :--- |
| `orange_list_widgets` | none | Return node status (`is_blocking`, `processing_state`) and info/warning/error messages |
| `orange_get_widget_summary` | `node_id_or_title`, `sample_rows=5` | Extract structured summaries, evaluation scores, confusion matrices, or report fallbacks |
| `orange_inspect_widget_signals` | `node_id_or_title` | Inspect active incoming and outgoing signal payloads on connected links |
| `orange_read_widget_table` | `node_id_or_title`, `channel`, `offset=0`, `limit=50`, `columns`, `direction="output"` | Paginate rows from any active `Table` or `Corpus` signal |
| `orange_export_widget_data` | `node_id_or_title`, `output_path`, `channel` | Export live `Table`/`Corpus` (`.tab`/`.csv`/`.tsv`/`.xlsx`), `DistMatrix` (`.dst`), or `Model` (`.pkcls`) |
| `orange_get_widget_report` | `node_id_or_title`, `save_html_path` | Call Orange's native `create_report_html()` on any widget and return text + HTML |
| `orange_build_workflow_report` | `output_html_path`, `node_ids`, `include_canvas=True` | Build a standalone multi-widget HTML report with embedded canvas PNG |
| `orange_export_widget_plot` | `node_id_or_title`, `output_path`, `fmt="auto"`, `width=1080`, `height=700` | Export plots natively via `graph_writers` (`.svg`, `.pdf`, `.png`, `.py`) or Qt fallback |
| `orange_capture_canvas` | `output_path`, `scale=2.0`, `clear_selection=True` | Render the full `SchemeEditWidget` canvas to a high-DPI PNG |
| `orange_capture_widget` | `node_id_or_title`, `output_path`, `width=1080`, `height=700`, `dismiss_advice=True`, `doc_index`, `learner_index` | Capture a widget's live GUI PNG (syncs `QWebEngineView` and hides quick-tip overlays) |
| `orange_capture_all_widgets` | `output_dir`, `include_canvas=True`, `node_ids`, `width=1080`, `height=700` | Batch-capture the workflow canvas and all/selected widgets into one folder |

### Headless Orange Python Core (`5`)

| Tool | Key Arguments | Purpose |
| :--- | :--- | :--- |
| `orange_core_inspect_dataset` | `source`, `sample_rows=10`, `compute_stats=True` | Load a file or built-in dataset and compute column types, missing counts, and summary stats |
| `orange_core_preprocess_data` | `source`, `steps`, `output_path`, `sample_rows=5` | Run `Orange.preprocess.PreprocessorList` steps and optionally save the output table |
| `orange_core_unsupervised` | `source`, `method`, `params`, `output_path`, `sample_rows=10` | Run PCA/t-SNE/MDS/Isomap/LDA, KMeans/DBSCAN/Hierarchical/Louvain, or distance metrics |
| `orange_core_evaluate_models` | `source`, `learners`, `sampling="cross_validation"`, `cv_folds=5`, `train_size=0.66`, `repeats=10`, `stratified=True`, `test_source` | Evaluate classification or regression learners via `Orange.evaluation` |
| `orange_core_run_python` | `code`, `source`, `sample_rows=10` | Run custom Python with `Orange`, `Table`, `Domain`, `np`, and optional loaded `data` |

---

## Repository Structure

```text
orange-mcp/
├── configs/
│   └── antigravity-mcp-config.example.json
├── src/orange_mcp/
│   ├── __init__.py          # Package version (0.3.0)
│   ├── __main__.py          # Entry point for `python -m orange_mcp`
│   ├── _helpers.py          # JSON sanitization, filename helper, Table loaders
│   ├── catalog.py           # Widget registry queries, datasets, official add-on manager
│   ├── core_engine.py       # Headless Orange.data, preprocess, clustering, evaluation, scripting
│   ├── live_bridge.py       # `orange-live` MainWindow launcher, lockfiles & Bearer HTTP JSON-RPC bridge
│   ├── ows.py               # Safe static .ows XML inspection (pickletools) & path patching
│   ├── runtime.py           # Embedded Qt host, `_dispatch()` live-bridge router & shutdown lifecycle
│   ├── scheme_session.py    # Shared Qt workflow session for embedded WidgetsScheme and MainWindow
│   ├── widget_introspect.py # Settings, Qt controls, signal inspection, OWReport & graph_writers
│   └── server.py            # FastMCP/MCPServer tool registration (47 tools) + stdio/HTTP runner
├── tests/
│   ├── test_core_engine.py  # Dataset fetch, preprocessing, clustering, ML eval, script & add-ons
│   ├── test_live_desktop.py # Live Desktop launch, attach, popups, undo/redo, capture & clean quit
│   ├── test_mcp_live.py     # Full stdio client round-trip + studio build, SVG, report & .ows save
│   └── test_ows.py          # Static XML inspection, path remapping & RecentPath serialization
├── LICENSE
├── pyproject.toml
├── README.md
└── README.id.md
```

---

## Testing and Known Notes

Run the test suite after installing dependencies:

```powershell
pytest -v
```

Latest verified test run on Python `3.12.16` with `Orange3==3.41.0` and all `18` official add-ons installed: `12 passed` across [`tests/test_core_engine.py`](tests/test_core_engine.py), [`tests/test_live_desktop.py`](tests/test_live_desktop.py), [`tests/test_mcp_live.py`](tests/test_mcp_live.py), and [`tests/test_ows.py`](tests/test_ows.py), including live stdio client round-trips in both embedded mode and a visible launched Orange Desktop `MainWindow` (node wiring, widget popup open/capture/close, canvas `QUndoStack` undo/redo, detach/re-attach, canvas PNG export, `.ows` saving, and clean shutdown).

Observed behavior when all `18` official add-ons are loaded on Python 3.12:
- `_textable.widgets.OWTextableTreetagger` inside `Orange3-Textable` fails to import during discovery because its dependency `treetaggerwrapper` calls `configparser.SafeConfigParser` (removed in Python 3.12). `orangecanvas.registry.discovery` logs a warning and skips that widget without interrupting the remaining `20` Textable widgets or other add-ons.
- `Orange3-Fairness` logs warnings at discovery time when optional `aif360` extras (`tensorflow`, `fairlearn`, `inFairness`) are absent; those specific algorithms stay unavailable while the remaining fairness widgets register normally.

---

## Security

`.ows` workflows can contain pickled widget states and `Python Script` (`OWPythonScript`) code blocks. `orange_inspect_ows` parses XML and scans pickle opcodes without calling `pickle.loads()`, so inspect any external `.ows` file and review its `python_scripts` field before loading it with `orange_open_workflow`. Note also that `orange_configure_widget(python_script=...)` and `orange_core_run_python` execute Python directly inside the server process (or inside the attached live Orange Desktop process), `orange_install_addon` installs packages into the active Python environment (`allow_official_only=True` restricts installations to packages listed in `https://orange.biolab.si/addons/list`), and the `orange-live` HTTP bridge binds exclusively to `127.0.0.1` with a random per-launch Bearer token (`secrets.token_urlsafe(24)`).

## License

MIT. See [LICENSE](LICENSE).
