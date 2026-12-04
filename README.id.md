# orange-mcp

Baca dokumentasi ini dalam [Bahasa Indonesia](README.id.md) atau [English](README.md).

`orange-mcp` mengubah aplikasi [Orange Data Mining](https://orangedatamining.com/) ([biolab/orange3](https://github.com/biolab/orange3)) menjadi server Model Context Protocol (MCP) dengan `47` tool yang bisa dipanggil melalui `stdio` maupun Streamable HTTP, sekaligus terhubung dua arah secara langsung ke jendela aplikasi Orange Desktop yang terbuka di layar (`orange-live`).

Di penggunaan sehari-hari, workflow Orange dijalankan lewat jendela desktop dan klik mouse. Akibatnya, agen AI atau skrip otomasi tidak bisa mengaudit file `.ows` yang berisi pickle tanpa risiko eksekusi, merangkai widget dari nol, berkolaborasi langsung di jendela desktop Orange bersama pengguna, mengubah kontrol Qt di dalam widget, membaca data pada kabel sinyal antar-node, atau mengambil screenshot `Corpus Viewer` yang dirender Chromium tanpa menulis kode penghubung berulang kali. `orange-mcp` membongkar keseluruhan platform Orange baik secara headless maupun live GUI lewat satu antarmuka MCP: audit `.ows` secara statis, penjelajahan katalog widget core beserta seluruh add-on resmi, attachment live desktop dengan riwayat Undo/Redo bersama, penyusunan workflow programatik, pengaturan kontrol widget secara langsung, pembacaan payload sinyal, pembuatan laporan HTML bawaan Orange, ekspor grafik vektor, screenshot DPI tinggi, dan eksekusi mesin Python `Orange.*`.

---

## Mengapa Arsitektur Server Dipisah Dua Thread dan Dijembatani ke Live GUI

Di Windows, PyQt5 dan `QtWebEngineWidgets` mewajibkan `QApplication` berjalan pada main thread OS, dan atribut `Qt.AA_ShareOpenGLContexts` harus dipasang sebelum `QApplication` dibuat. Di sisi lain, SDK MCP Python (`mcp>=2.0.0`) menjalankan event loop asinkron menggunakan `anyio`.

Jika main thread diblokir oleh event loop jaringan/stdio, event paint Qt, loading WebEngine, dan antrean sinyal `WidgetsSignalManager` di Orange akan berhenti. Karena itu [`server.py`](src/orange_mcp/server.py) membalik pola server biasa dan [`live_bridge.py`](src/orange_mcp/live_bridge.py) menyediakan jembatan HTTP terautentikasi ke jendela desktop Orange:

1. `main()` menginisialisasi `QApplication` di main thread lalu menjalankan `app.exec_()`.
2. Sebuah daemon thread terpisah (`orange-mcp-transport`) menjalankan `anyio.run(mcp.run_stdio_async)` atau `mcp.run_streamable_http_async(...)`.
3. Operasi Python murni (`ows.py`, daftar dataset/add-on di `catalog.py`, serta `core_engine.py`) langsung dijalankan tanpa menunggu Qt.
4. Dalam mode embedded, setiap operasi canvas, kontrol widget, laporan HTML, atau screenshot dikirim lewat `_runtime.run_on_qt(...)` (`Qt.QueuedConnection` + `Future`) menuju [`SchemeSession`](src/orange_mcp/scheme_session.py).
5. Saat terhubung ke jendela Orange Desktop yang terbuka (`orange-live` / `python -m orange_mcp.live_bridge`), `_runtime._dispatch()` meneruskan perintah workflow, kontrol widget, sinyal, Undo/Redo, popup widget, dan capture melalui HTTP JSON-RPC localhost (`127.0.0.1:<port>/rpc`, token Bearer, penemuan instance di `~/.orange-mcp/instances/orange_<pid>.json`) ke `BridgeOMain`, lalu mengeksekusinya di main Qt thread milik `MainWindow`.

```text
MCP Client (Antigravity / Claude Desktop / Cursor / Skrip Python)
   │
   │  JSON-RPC melalui stdio atau Streamable HTTP
   ▼
orange_mcp.server (Worker Thread / anyio)
   │
   ├── Jalur Cepat Python Murni (tanpa UI Qt)
   │     ├── ows.py          -> parse XML + ast.literal_eval + scan opcode pickletools
   │     ├── catalog.py      -> dataset bawaan/remote & daftar resmi add-on biolab
   │     └── core_engine.py  -> Orange.data, preprocess, distance, clustering, ML evaluation
   │
   └── Router Dispatch Qt (OrangeRuntime._dispatch)
         │
         ├── Mode Embedded (Qt.QueuedConnection -> SchemeSession lokal)
         │     └── WidgetsScheme headless + WidgetsSignalManager + Qt/WebEngine offscreen
         │
         └── Mode Live Desktop (Bearer HTTP JSON-RPC -> 127.0.0.1:<port>/rpc)
               ▼
         orange-live (Proses Orange.canvas.mainwindow.MainWindow terpisah)
               ├── Lockfile Penemuan   (~/.orange-mcp/instances/orange_<pid>.json)
               ├── SchemeEditWidget     (QUndoStack bersama + sinkronisasi node mouse & MCP)
               ├── Popup Widget Hidup   (ekivalen klik ganda lewat orange_live_open_widget)
               └── Sinyal/Plot/Capture  (membaca & mengekspor workflow yang tampil di layar)
```

---

## Alur Kerja Lengkap (Dari Awal Sampai Output)

Supaya jelas bagaimana seluruh tool bekerja sebagai satu rangkaian, bagian ini mengikuti enam alur penggunaan nyata di dalam `orange-mcp`.

### Alur 1: Mengaudit, Memperbaiki Path, dan Menjalankan File `.ows` yang Sudah Ada

Saat menerima file `.ows` dari orang lain atau proyek lama, path dataset lokal dan file stopword sering kali tidak cocok dengan komputer baru, dan di dalamnya bisa tersimpan kode `Python Script` maupun properti widget berbasis pickle. Urutan kerjanya berjalan seperti ini:

```text
orange_inspect_ows
   │  (membaca XML dan men-scan opcode pickle; tidak memanggil pickle.loads())
   ├──► mengembalikan daftar missing_files[] dan isi python_scripts[]
   ▼
orange_prepare_ows
   │  (mengganti path yang hilang & opsional menyalakan autocommit=True ke salinan baru)
   ▼
orange_open_workflow
   │  (memuat WidgetsScheme, mengatur basedir, menunggu propagasi sinyal selesai)
   ├──► orange_get_widget_summary / orange_read_widget_table
   └──► orange_capture_canvas / orange_capture_widget / orange_capture_all_widgets
```

1. Panggil `orange_inspect_ows(ows_path)` lebih dulu. Di file `.ows`, Orange menyimpan konfigurasi widget dalam format `literal` atau pickle yang di-encode base64. Modul `ows.py` memindai byte pickle memakai `pickletools.genops()` (sambil melewati simbol modul/kelas sebelum `STACK_GLOBAL`) alih-alih `pickle.loads()`, jadi tidak ada objek Python asing yang dieksekusi saat audit. Hasilnya memuat struktur node, link, nilai `autocommit`, isi kode tiap node `OWPythonScript`, dan path eksternal yang hilang.
2. Jika ada path dataset atau filter stopword yang rusak (`RecentPath`, `sw_path`, `lx_path`), panggil `orange_prepare_ows(source_path, output_path, file_overrides=..., enable_autocommit=True)` untuk membuat salinan `.ows` baru yang sudah diperbaiki tanpa mengubah file `.ows` asli.
3. Panggil `orange_open_workflow(ows_path, basedir=..., wait_timeout=90.0)` untuk membangun `WidgetsScheme` hidup, menunggu `signal_manager.is_pending()` dan `processingState` seluruh widget selesai, serta otomatis menekan `apply()` pada node yang sebelumnya berstatus `autocommit=False`.
4. Ambil hasil terstruktur melalui `orange_get_widget_summary` (mendukung ekstraksi khusus `Corpus Viewer`, `Corpus`, `Preprocess Text`, `Data Table`, `Bag of Words`, `File`, `Python Script`, `Distributions`, `Test and Score`, `Confusion Matrix`, `Predictions`, serta fallback generik untuk widget lain) atau tangkap tampilan aslinya dengan `orange_capture_canvas` dan `orange_capture_widget`. Saat memotret `Corpus Viewer`, runtime menunggu event `QWebEngineView.loadFinished` lebih dulu agar panel token Chromium tidak kosong, lalu menyembunyikan banner tip `MessageOverlayWidget` setelah jendela ditampilkan.

### Alur 2: Membongkar Katalog Widget, Dataset, dan Koleksi Add-on

Kemampuan Orange tidak berhenti di core `Orange3`. `orange-mcp` membaca langsung `QtWidgetRegistry`, direktori dataset bawaan Orange, repositori online `datasets.biolab.si`, dan daftar resmi `https://orange.biolab.si/addons/list`:

```text
orange_list_addons           -> cek 18 add-on resmi vs paket yang sudah terpasang
orange_install_addon         -> pasang add-on resmi & reset cache widget registry
orange_list_categories       -> lihat semua kategori yang terdaftar di registry
orange_search_widgets        -> cari widget berdasarkan kata kunci, kategori, atau tipe sinyal
orange_describe_widget       -> periksa input, output, SettingsHandler, source file & plot writer
orange_list_datasets / fetch -> telusuri dataset bawaan maupun online lalu ekspor ke file lokal
```

Pada lingkungan uji Python 3.12 dengan `Orange3==3.41.0` dan seluruh `18` add-on resmi yang kompatibel terpasang (`22` paket Orange terdaftar di `.venv`), `orange_list_categories` mendata `286` widget yang tersebar di `25` kategori:

- **Core Orange (`7` kategori):** `Data` (12), `Transform` (25), `Visualize` (20), `Model` (20), `Evaluate` (9), `Unsupervised` (19), `Orange Obsolete` (2).
- **Add-on resmi (`18` kategori):** `Text Mining` (30), `Spectroscopy` (20), `Textable` (20), `Bioinformatics` (16), `Time Series` (15), `Network` (11), `Single Cell` (11), `Prototypes` (9), `Educational` (8), `Fairness` (7), `Survival Analysis` (7), `Geo` (6), `Explain` (5), `Image Analytics` (5), `Pumice` (4), `Associate` (2), `SNOM` (2), `World Happiness` (1).

### Alur 3: Menyusun, Menyambung, dan Mengatur Workflow dari Nol (Workflow Studio)

Jika belum punya file `.ows` sama sekali, pipeline Orange bisa dibangun node demi node langsung melalui MCP lalu disimpan menjadi file `.ows` standar:

```text
orange_create_workflow
   │
   ▼
orange_add_node (File / Corpus / Python Script / Model / Plot / Add-on apa pun)
   │  (memberi node_id unik & posisi grid otomatis atau koordinat [x, y] manual)
   ▼
orange_connect_nodes
   │  (mencocokkan channel Output -> Input lewat orangecanvas.scheme.link)
   ▼
orange_inspect_widget_controls ──► orange_configure_widget
   │  (baca setting, opsi dropdown Qt & batas angka; ubah parameter, skrip, tombol, lalu commit)
   ▼
orange_save_workflow
   │  (menyinkronkan properti widget hidup & menulis XML .ows versi 2.0)
```

- `orange_connect_nodes` memeriksa kecocokan tipe sinyal menggunakan `orangecanvas.scheme.link.possible_links()` dan `compatible_channels()`. Saat nama `source_channel` atau `target_channel` dikosongkan, sistem memilih pasangan channel kompatibel yang berstatus `default` terlebih dahulu.
- `orange_inspect_widget_controls` membongkar isi `settingsHandler.known_settings`, `widget.controls`, dan seluruh elemen Qt anak (`QCheckBox`, `QRadioButton`, `QComboBox` beserta isi daftarnya, `QSpinBox`, `QDoubleSpinBox`, `QSlider`, `QLineEdit`, serta tombol `QPushButton`).
- `orange_configure_widget` mendukung perubahan atribut langsung maupun bersarang (seperti `graph.point_width`), pemuatan file lokal otomatis saat mengisi `file_path` pada `OWFile` atau `OWCorpus`, penulisan ulang dan eksekusi skrip di `OWPythonScript`, penekanan tombol UI bernama tertentu (`"Apply"`, `"Reload"`, dan sejenisnya), serta pemanggilan `unconditional_commit`, `apply`, atau `commit.now()` diikuti penungguan sinyal downstream hingga stabil.

### Alur 4: Membaca Sinyal, Data Tabel, Laporan HTML Bawaan, dan Grafik Vektor

Begitu workflow berjalan, data tidak harus dibaca lewat screenshot saja:

- `orange_inspect_widget_signals` membaca seluruh link masuk dan keluar dari sebuah node, membuka pembungkus `LazyValue` dari `SignalManager`, lalu melaporkan tipe objek yang mengalir di kabel (`Table`, `Corpus`, `DistMatrix`, `Results`, `Learner`, atau `Model`).
- `orange_read_widget_table` mengambil baris data asli dari `Table` atau `Corpus` di output maupun input widget dengan parameter `offset`, `limit`, dan pemilihan `columns`.
- `orange_export_widget_data` menyimpan `Table`/`Corpus` ke format `.tab`, `.csv`, `.tsv`, atau `.xlsx`, `DistMatrix` ke `.dst`, serta `Model` terlatih ke `.pkcls`.
- `orange_get_widget_report` memanggil metode asli `widget.create_report_html()` yang ada di hampir semua widget Orange, sedangkan `orange_build_workflow_report` menggabungkan gambar diagram canvas (base64 PNG) dan bagian laporan HTML dari banyak widget ke satu file HTML utuh.
- `orange_export_widget_plot` memeriksa `widget.graph_name` dan `widget.graph_writers` (pada widget visualisasi seperti `Scatter Plot`, `Distributions`, `Box Plot`, atau `Heat Map`) untuk mengekspor file `.svg`, `.pdf`, `.png`, atau skrip Matplotlib `.py` secara langsung tanpa dialog file Qt. Untuk widget yang tidak mendefinisikan `graph_writers`, tool beralih ke `QSvgGenerator`, `QPdfWriter`, atau `QWidget.grab()`.

### Alur 5: Menjalankan Pipeline Python Orange Tanpa GUI (`orange_core_*`)

Untuk pemeriksaan statistik cepat, preprocessing tabel, clustering, reduksi dimensi, atau cross-validation yang tidak membutuhkan jendela widget, paket `orange_core_*` memanggil library Python `Orange` secara langsung:

1. `orange_core_inspect_dataset`: memuat file dataset lokal atau dataset bawaan (`"iris"`, `"housing"`, `"titanic"`, dan lainnya) lalu menghitung tipe domain serta `min`, `max`, `mean`, `median`, `std`, jumlah missing value, dan distribusi kelas.
2. `orange_core_preprocess_data`: menjalankan rantai `Orange.preprocess.PreprocessorList` (`impute`, `continuize`, `normalize` SD atau Span, `discretize`, `remove_constant`, `remove_nan_rows`, `remove_nan_columns`, `select_best_features`, `project_pca`, `randomize`) dan menyimpannya ke file jika diminta.
3. `orange_core_unsupervised`: menjalankan proyeksi (`pca`, `tsne`, `mds`, `isomap`, `lda`, `truncated_svd`, `sparse_pca`), clustering (`kmeans`, `dbscan`, `hierarchical`, `louvain` lengkap dengan jumlah anggota klaster dan skor silhouette), atau perhitungan matriks jarak (`euclidean`, `manhattan`, `cosine`, `pearson`, `spearman`, `jaccard`, `hamming`, `mahalanobis`).
4. `orange_core_evaluate_models`: melatih dan menguji daftar model dari `Orange.modelling`, `Orange.classification`, dan `Orange.regression` memakai `CrossValidation`, `ShuffleSplit`, `LeaveOneOut`, `TestOnTrainingData`, atau `TestOnTestData`, lalu mengembalikan skor klasifikasi (`CA`, `AUC`, `F1`, `Prec`, `Recall`, `MCC`, `LogLoss`) atau regresi (`MSE`, `RMSE`, `MAE`, `R2`, `SMAPE`).
5. `orange_core_run_python`: mengeksekusi potongan kode Python dengan `Orange`, `Table`, `Domain`, `np`, dan dataset `data` yang sudah disiapkan, lalu menangkap `stdout`, nilai `result` yang aman untuk JSON, serta ringkasan tabel `out_data`.

### Alur 6: Berinteraksi Langsung ke Jendela Aplikasi Orange Desktop (`orange_live_*`)

Alih-alih bekerja di balik layar saja, client MCP dapat meluncurkan atau menyambungkan diri ke jendela Orange Data Mining Desktop asli sehingga pengguna dan AI mengedit workflow yang sama secara langsung:

```text
CLI orange-live  ATAU  orange_live_launch
   │  (membuka Orange.canvas MainWindow + server JSON-RPC Bearer di localhost)
   ▼
orange_live_list_instances ──► orange_live_attach
   │  (mengalihkan add_node, connect_nodes, configure_widget, capture_* ke MainWindow)
   ├──► Edit canvas pakai mouse  <──►  Edit lewat SchemeEditWidget MCP
   │      (peta node tersinkron dinamis; berbagi satu QUndoStack)
   ├──► orange_live_open_widget / orange_live_close_widget  (buka/sembunyikan popup widget)
   ├──► orange_live_undo / orange_live_redo                 (Undo/Redo langsung di canvas)
   └──► orange_live_detach  (jendela tetap hidup)  ATAU  orange_live_close_app (tutup aplikasi)
```

1. Jalankan jendela interaktif dari terminal lewat `orange-live` (`python -m orange_mcp.live_bridge`), atau minta agen AI membukanya dengan `orange_live_launch(attach=True)`. Jika Anda sudah menyusun workflow di mode embedded, `transfer_current_workflow=True` otomatis membuat file handoff `.ows` dan membukanya di jendela desktop tersebut.
2. Saat ada beberapa jendela terbuka, `orange_live_list_instances` mengecek proses yang aktif serta lockfile `~/.orange-mcp/instances/orange_<pid>.json`, lalu menghapus entry PID lama yang sudah mati sebelum menampilkan port dan judul jendela yang masih berjalan. Gunakan `orange_live_attach(pid_or_port=...)` untuk mengarahkan MCP ke jendela tertentu.
3. Karena [`SchemeSession`](src/orange_mcp/scheme_session.py) bekerja melalui `CanvasMainWindow.current_document()` (`SchemeEditWidget`) dan menjalankan `_sync_node_map()` pada setiap pemanggilan, widget yang Anda geser atau hubungkan secara manual langsung terbaca di `orange_get_workflow_graph`, sementara setiap `orange_add_node`, `orange_remove_node`, `orange_connect_nodes`, dan `orange_disconnect_nodes` masuk ke `QUndoStack` asli Orange (`orange_live_undo` / `orange_live_redo`).
4. Perilaku klik ganda juga tersedia lewat MCP: `orange_live_open_widget` menampilkan jendela popup Qt milik suatu widget di layar (`widget.show()`, `raise_()`, `activateWindow()`), dan `orange_live_close_widget` menyembunyikannya lagi tanpa menghapus node.
5. Menutup client MCP memanggil `shutdown_local()` sehingga jendela Orange Desktop yang terbuka tetap bertahan di layar untuk diedit secara manual hingga Anda menutupnya sendiri atau memanggil `orange_live_close_app`.

### Contoh Alur Nyata dalam Satu Sesi

Berikut urutan pemanggilan tool saat client MCP menyusun analisis dari file CSV mentah (`mini.csv`) sampai menghasilkan laporan dan file `.ows`:

1. Buat canvas kosong lewat `orange_create_workflow({"title": "Iris PCA"})`.
2. Tambahkan tiga node: `orange_add_node({"widget_name_or_qname": "File", "settings": {"file_path": "mini.csv"}})`, lalu `orange_add_node({"widget_name_or_qname": "PCA"})`, lalu `orange_add_node({"widget_name_or_qname": "Scatter Plot"})`. Setiap pemanggilan mengembalikan `node_id` (`"0"`, `"1"`, `"2"`).
3. Sambungkan dengan `orange_connect_nodes({"source_node": "0", "target_node": "1"})` dan `orange_connect_nodes({"source_node": "1", "target_node": "2"})`. Orange otomatis mencocokkan channel `Data -> Data` pada kabel pertama dan `Transformed Data -> Data` pada kabel kedua.
4. Periksa aliran data: panggil `orange_inspect_widget_signals({"node_id_or_title": "1"})` untuk memastikan sinyal aktif, lalu `orange_read_widget_table({"node_id_or_title": "1", "channel": "Transformed Data", "limit": 10})` untuk membaca koordinat PCA.
5. Ekspor hasil akhir: panggil `orange_export_widget_plot({"node_id_or_title": "2", "output_path": "scatter.svg", "fmt": "svg"})` untuk grafik vektor, `orange_build_workflow_report({"output_html_path": "report.html", "include_canvas": true})` untuk laporan HTML, dan `orange_save_workflow({"output_path": "pca_pipeline.ows"})` bila workflow ingin dibuka kembali di Orange Desktop.

---

## Instalasi

`orange-mcp` berjalan di Python `3.11` dan `3.12` (diuji di Windows 11 pada Python `3.12.16`, `Orange3==3.41.0`, `PyQt5==5.15.11`, dan `PyQtWebEngine==5.15.7`).

Menggunakan [`uv`](https://docs.astral.sh/uv/):

```powershell
git clone https://github.com/CieL7s/orange-mcp.git
cd orange-mcp

uv venv --python 3.12 .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

# 1. Server inti Orange3 + pengujian:
uv pip install -e ".[dev]"

# 2. Core + Text Mining (Orange3-Text, Textable, PySastrawi):
uv pip install -e ".[text,report,dev]"

# 3. Suite penuh (seluruh add-on resmi yang kompatibel + helper PDF/Excel + test):
uv pip install -e ".[all-addons,report,dev]"
```

Grup dependensi opsional yang tersedia di [`pyproject.toml`](pyproject.toml):
- `text`: `Orange3-Text`, `Orange3-Textable`, `PySastrawi`
- `analytics`: `Orange3-Associate`, `Orange3-Explain`, `Orange3-Fairness`, `Orange3-Network`, `Orange3-Timeseries`, `Orange3-Survival-Analysis`, `Orange3-Geo`, `Orange3-Educational`, `Orange3-Prototypes`, `Orange3-WorldHappiness`, `Orange3-Pumice`
- `vision`: `Orange3-ImageAnalytics`
- `science`: `Orange3-Bioinformatics`, `Orange3-SingleCell`, `Orange-Spectroscopy`, `Orange-SNOM`
- `all-addons`: menggabungkan `text`, `analytics`, `vision`, dan `science`
- `report`: `reportlab`, `openpyxl`

---

## Konfigurasi Client MCP

### Antigravity / Claude Desktop / Cursor (`stdio`)

Lihat contoh di [`configs/antigravity-mcp-config.example.json`](configs/antigravity-mcp-config.example.json). Arahkan `command` ke interpreter `.venv`:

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

### Jendela Desktop Interaktif (`orange-live`)

Buka jendela Orange Desktop mandiri yang sudah membawa jembatan MCP terautentikasi agar client MCP apa pun bisa menemukannya dan langsung terhubung:

```powershell
.venv\Scripts\orange-live.exe
# Atau:
.venv\Scripts\python.exe -m orange_mcp.live_bridge
```

### Streamable HTTP

```bash
orange-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

---

## Daftar Lengkap `47` Tool MCP

### Kontrol Jendela Live Orange Desktop (`10`)

| Tool | Parameter Utama | Fungsi |
| :--- | :--- | :--- |
| `orange_live_list_instances` | tidak ada | Menemukan seluruh jendela live Orange Desktop yang menjalankan jembatan MCP |
| `orange_live_launch` | `ows_path`, `attach=True`, `transfer_current_workflow=True`, `show_welcome=False`, `wait_timeout=90.0` | Membuka jendela GUI Orange Desktop yang terlihat di layar dan menyambungkan kontrol MCP |
| `orange_live_attach` | `pid_or_port` | Menyambungkan seluruh tool workflow MCP ke jendela Orange Desktop yang sudah berjalan |
| `orange_live_detach` | tidak ada | Melepas kontrol MCP dari jendela desktop tanpa menutup aplikasinya |
| `orange_live_bring_to_front` | tidak ada | Mengangkat dan memfokuskan jendela live Orange Desktop ke depan layar |
| `orange_live_open_widget` | `node_id_or_title`, `width`, `height` | Membuka dan memfokuskan jendela GUI widget secara langsung (setara klik ganda) |
| `orange_live_close_widget` | `node_id_or_title` | Menyembunyikan jendela popup widget tanpa menghapus node dari workflow |
| `orange_live_undo` | tidak ada | Menjalankan Undo pada stack canvas milik jendela live Orange Desktop |
| `orange_live_redo` | tidak ada | Menjalankan Redo pada stack canvas milik jendela live Orange Desktop |
| `orange_live_close_app` | tidak ada | Menutup aplikasi live Orange Desktop secara bersih lalu melepas koneksi |

### Katalog, Dataset, dan Add-on (`8`)

| Tool | Parameter Utama | Fungsi |
| :--- | :--- | :--- |
| `orange_environment_info` | tidak ada | Mengecek versi Python, Qt, Orange3, seluruh add-on terpasang, dan metadata workflow aktif/live |
| `orange_list_categories` | `refresh_registry=False` | Melihat daftar kategori dan jumlah widget di registry Orange |
| `orange_search_widgets` | `query`, `category`, `input_type`, `output_type`, `limit=80` | Mencari widget berdasarkan kata kunci, kategori, atau tipe sinyal input/output |
| `orange_describe_widget` | `widget_name_or_qname`, `include_settings_schema=True`, `include_source=False` | Membongkar channel input/output, skema `SettingsHandler`, plot writer, docstring, dan path sumber |
| `orange_list_datasets` | `include_remote=False`, `search`, `language`, `limit=100` | Melihat dataset bawaan Orange, cache lokal, dan indeks `datasets.biolab.si` |
| `orange_fetch_dataset` | `name_or_id`, `output_path`, `export_format="tab"`, `sample_rows=5` | Memuat atau mengunduh dataset bawaan/online, mengekspor ke file, dan merangkum skema |
| `orange_list_addons` | `include_official_registry=True` | Membandingkan add-on yang terpasang dengan daftar resmi `https://orange.biolab.si/addons/list` |
| `orange_install_addon` | `package_names`, `allow_official_only=True` | Memasang add-on resmi Orange dan menghapus cache registry agar widget baru langsung terbaca |

### Audit Statis `.ows` dan Perbaikan Path (`2`)

| Tool | Parameter Utama | Fungsi |
| :--- | :--- | :--- |
| `orange_inspect_ows` | `ows_path` | Membaca XML `.ows` dan scan opcode pickle tanpa `pickle.loads()`; mengembalikan node, link, path hilang, dan script |
| `orange_prepare_ows` | `source_path`, `output_path`, `file_overrides`, `enable_autocommit=False` | Mengubah path file (`RecentPath`, `sw_path`, `lx_path`) serta opsi `autocommit` ke salinan `.ows` baru |

### Workflow Studio dan Kontrol Widget Hidup (`11`)

| Tool | Parameter Utama | Fungsi |
| :--- | :--- | :--- |
| `orange_create_workflow` | `title=""`, `description=""`, `basedir` | Membuat canvas `WidgetsScheme` kosong baru |
| `orange_open_workflow` | `ows_path`, `basedir`, `wait_timeout=90.0`, `auto_commit_manual_nodes=True` | Membuka `.ows`, menunggu sinyal stabil, dan memicu node `autocommit=False` |
| `orange_save_workflow` | `output_path`, `pretty=True` | Menyinkronkan pengaturan widget (`sync_node_properties()`) lalu menulis XML `.ows` versi 2.0 |
| `orange_get_workflow_graph` | tidak ada | Mengambil daftar node, koordinat, link, channel, dan status sinyal aktif |
| `orange_add_node` | `widget_name_or_qname`, `title`, `position`, `settings`, `python_script`, `wait_timeout=45.0` | Menambahkan widget apa saja dari katalog ke dalam workflow aktif |
| `orange_remove_node` | `node_id_or_title` | Menghapus node beserta link yang terhubung |
| `orange_connect_nodes` | `source_node`, `target_node`, `source_channel`, `target_channel`, `wait_timeout=60.0` | Menyambung dua node secara eksplisit atau otomatis berdasarkan kecocokan tipe sinyal |
| `orange_disconnect_nodes` | `source_node`, `target_node`, `source_channel`, `target_channel` | Memutus link antara dua node |
| `orange_inspect_widget_controls` | `node_id_or_title` | Membaca nilai setting hidup, `widget.controls`, pilihan combo/slider/tombol Qt, dan plot writer |
| `orange_configure_widget` | `node_id_or_title`, `settings`, `python_script`, `button_text`, `trigger_commit=True`, `wait_timeout=60.0` | Mengubah parameter, path file, skrip `OWPythonScript`, menekan tombol Qt, dan melakukan commit |
| `orange_close_workflow` | tidak ada | Mengosongkan workflow aktif (mempertahankan jendela live Orange Desktop tetap terbuka di canvas kosong) |

### Sinyal, Pembacaan Tabel, Laporan Bawaan, dan Ekspor Visual (`11`)

| Tool | Parameter Utama | Fungsi |
| :--- | :--- | :--- |
| `orange_list_widgets` | tidak ada | Melihat status eksekusi (`is_blocking`, `processing_state`) dan pesan info/warning/error tiap node |
| `orange_get_widget_summary` | `node_id_or_title`, `sample_rows=5` | Mengambil ringkasan terstruktur, skor evaluasi, confusion matrix, atau fallback laporan |
| `orange_inspect_widget_signals` | `node_id_or_title` | Memeriksa payload sinyal masuk dan keluar pada seluruh link yang terhubung |
| `orange_read_widget_table` | `node_id_or_title`, `channel`, `offset=0`, `limit=50`, `columns`, `direction="output"` | Membaca baris data `Table` atau `Corpus` secara terpaginasi |
| `orange_export_widget_data` | `node_id_or_title`, `output_path`, `channel` | Mengekspor `Table`/`Corpus` (`.tab`/`.csv`/`.tsv`/`.xlsx`), `DistMatrix` (`.dst`), atau `Model` (`.pkcls`) |
| `orange_get_widget_report` | `node_id_or_title`, `save_html_path` | Menjalankan `create_report_html()` bawaan widget dan mengembalikan ringkasan teks + HTML |
| `orange_build_workflow_report` | `output_html_path`, `node_ids`, `include_canvas=True` | Menyusun laporan HTML gabungan berisi diagram canvas dan laporan HTML banyak widget |
| `orange_export_widget_plot` | `node_id_or_title`, `output_path`, `fmt="auto"`, `width=1080`, `height=700` | Mengekspor grafik lewat `graph_writers` (`.svg`, `.pdf`, `.png`, `.py`) atau fallback Qt |
| `orange_capture_canvas` | `output_path`, `scale=2.0`, `clear_selection=True` | Merender diagram `SchemeEditWidget` menjadi PNG DPI tinggi |
| `orange_capture_widget` | `node_id_or_title`, `output_path`, `width=1080`, `height=700`, `dismiss_advice=True`, `doc_index`, `learner_index` | Mengambil screenshot GUI widget (menunggu `QWebEngineView` dan menyembunyikan banner tip) |
| `orange_capture_all_widgets` | `output_dir`, `include_canvas=True`, `node_ids`, `width=1080`, `height=700` | Memotret canvas sekaligus seluruh/sebagian widget ke satu folder |

### Mesin Python Orange Headless (`5`)

| Tool | Parameter Utama | Fungsi |
| :--- | :--- | :--- |
| `orange_core_inspect_dataset` | `source`, `sample_rows=10`, `compute_stats=True` | Memuat file atau dataset bawaan serta menghitung statistik tiap kolom |
| `orange_core_preprocess_data` | `source`, `steps`, `output_path`, `sample_rows=5` | Menjalankan pipeline `Orange.preprocess.PreprocessorList` dan menyimpan hasil bila perlu |
| `orange_core_unsupervised` | `source`, `method`, `params`, `output_path`, `sample_rows=10` | Menjalankan PCA/t-SNE/MDS/Isomap/LDA, KMeans/DBSCAN/Hierarchical/Louvain, atau matriks jarak |
| `orange_core_evaluate_models` | `source`, `learners`, `sampling="cross_validation"`, `cv_folds=5`, `train_size=0.66`, `repeats=10`, `stratified=True`, `test_source` | Menguji model klasifikasi atau regresi melalui `Orange.evaluation` |
| `orange_core_run_python` | `code`, `source`, `sample_rows=10` | Menjalankan skrip Python kustom dengan `Orange`, `Table`, `Domain`, `np`, dan `data` |

---

## Struktur Repositori

```text
orange-mcp/
├── configs/
│   └── antigravity-mcp-config.example.json
├── src/orange_mcp/
│   ├── __init__.py          # Versi paket (0.3.0)
│   ├── __main__.py          # Entry point untuk `python -m orange_mcp`
│   ├── _helpers.py          # Helper sanitasi JSON, nama file aman, dan loader Table
│   ├── catalog.py           # Kueri widget registry, dataset, dan pengelola add-on resmi
│   ├── core_engine.py       # Eksekusi headless Orange.data, preprocess, clustering, evaluasi & skrip
│   ├── live_bridge.py       # Peluncur MainWindow `orange-live`, lockfile & jembatan Bearer HTTP RPC
│   ├── ows.py               # Parser XML .ows aman (pickletools) & pembaruan path
│   ├── runtime.py           # Host Qt embedded, router `_dispatch()` & lifecycle penutupan stdio
│   ├── scheme_session.py    # Sesi workflow bersama untuk WidgetsScheme embedded dan MainWindow
│   ├── widget_introspect.py # Settings, kontrol Qt, inspeksi sinyal, OWReport & graph_writers
│   └── server.py            # Pendaftaran 47 tool MCP & runner stdio/HTTP
├── tests/
│   ├── test_core_engine.py  # Uji dataset, preprocessing, clustering, evaluasi ML, skrip & add-on
│   ├── test_live_desktop.py # Uji peluncuran Live Desktop, attach, popup, undo/redo, capture & tutup
│   ├── test_mcp_live.py     # Uji round-trip stdio + buat workflow, SVG, laporan HTML & simpan .ows
│   └── test_ows.py          # Uji inspeksi XML statis, patch path & serialisasi RecentPath
├── LICENSE
├── pyproject.toml
├── README.md
└── README.id.md
```

---

## Pengujian dan Catatan Kompatibilitas

Jalankan seluruh pengujian dengan:

```powershell
pytest -v
```

Hasil uji terakhir pada Python `3.12.16` dengan `Orange3==3.41.0` dan seluruh `18` add-on resmi terpasang: `12 passed` di [`tests/test_core_engine.py`](tests/test_core_engine.py), [`tests/test_live_desktop.py`](tests/test_live_desktop.py), [`tests/test_mcp_live.py`](tests/test_mcp_live.py), dan [`tests/test_ows.py`](tests/test_ows.py), mencakup round-trip client stdio baik dalam mode embedded maupun pada jendela nyata Orange Desktop `MainWindow` (merangkai node, buka/capture/tutup popup widget, undo/redo `QUndoStack` canvas, detach/re-attach, ekspor PNG canvas, simpan `.ows`, serta penutupan bersih).

Dua catatan nyata saat seluruh `18` add-on resmi dijalankan pada Python 3.12:
- Modul `_textable.widgets.OWTextableTreetagger` di dalam `Orange3-Textable` gagal diimpor saat discovery karena paket `treetaggerwrapper` masih memanggil `configparser.SafeConfigParser` (sudah dihapus di Python 3.12). `orangecanvas.registry.discovery` mencatat peringatan dan melewati widget tersebut tanpa mengganggu `20` widget Textable lainnya maupun add-on lain.
- `Orange3-Fairness` mencetak peringatan saat modul opsional `aif360` (`tensorflow`, `fairlearn`, `inFairness`) belum terpasang; algoritma spesifik tersebut tidak aktif sementara widget fairness lainnya tetap berjalan.

---

## Catatan Keamanan

File `.ows` dapat menyimpan state widget berbentuk pickle dan blok kode `Python Script` (`OWPythonScript`). `orange_inspect_ows` hanya mem-parse XML dan memindai opcode pickle tanpa memanggil `pickle.loads()`, jadi periksa selalu `.ows` eksternal dan daftar `python_scripts` sebelum memuatnya lewat `orange_open_workflow`. Perhatikan juga bahwa `orange_configure_widget(python_script=...)` dan `orange_core_run_python` menjalankan kode Python di dalam proses server (atau di dalam proses live Orange Desktop yang sedang terhubung), `orange_install_addon` memasang paket ke environment Python aktif (`allow_official_only=True` membatasi instalasi ke daftar paket di `https://orange.biolab.si/addons/list`), dan jembatan HTTP `orange-live` hanya mendengarkan `127.0.0.1` dengan token Bearer acak per peluncuran (`secrets.token_urlsafe(24)`).

## Lisensi

MIT. Lihat [LICENSE](LICENSE).
