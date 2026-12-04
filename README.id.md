# orange-mcp

Baca dokumentasi ini dalam [Bahasa Indonesia](README.id.md) atau [English](README.md).

`orange-mcp` mengubah aplikasi [Orange Data Mining](https://orangedatamining.com/) ([biolab/orange3](https://github.com/biolab/orange3)) menjadi server Model Context Protocol (MCP) dengan `37` tool yang bisa dipanggil melalui `stdio` maupun Streamable HTTP.

Di penggunaan sehari-hari, workflow Orange dijalankan lewat jendela desktop dan klik mouse. Akibatnya, agen AI atau skrip otomasi tidak bisa mengaudit file `.ows` yang berisi pickle tanpa risiko eksekusi, merangkai widget dari nol, mengubah kontrol Qt di dalam widget, membaca data pada kabel sinyal antar-node, atau mengambil screenshot `Corpus Viewer` yang dirender Chromium tanpa menulis kode penghubung berulang kali. `orange-mcp` membongkar keseluruhan ekosistem Orange lewat satu antarmuka MCP: audit `.ows` secara statis, penjelajahan katalog widget core beserta seluruh add-on resmi, penyusunan workflow programatik, pengaturan kontrol widget secara langsung, pembacaan payload sinyal, pembuatan laporan HTML bawaan Orange, ekspor grafik vektor, screenshot DPI tinggi, dan eksekusi mesin Python `Orange.*` secara headless.

---

## Mengapa Arsitektur Server Dipisah Dua Thread

Di Windows, PyQt5 dan `QtWebEngineWidgets` mewajibkan `QApplication` berjalan pada main thread OS, dan atribut `Qt.AA_ShareOpenGLContexts` harus dipasang sebelum `QApplication` dibuat. Di sisi lain, SDK MCP Python (`mcp>=2.0.0`) menjalankan event loop asinkron menggunakan `anyio`.

Jika main thread diblokir oleh event loop jaringan/stdio, event paint Qt, loading WebEngine, dan antrean sinyal `WidgetsSignalManager` di Orange akan berhenti. Karena itu [`server.py`](src/orange_mcp/server.py) membalik pola server biasa:

1. `main()` menginisialisasi `QApplication` di main thread lalu menjalankan `app.exec_()`.
2. Sebuah daemon thread terpisah (`orange-mcp-transport`) menjalankan `anyio.run(mcp.run_stdio_async)` atau `mcp.run_streamable_http_async(...)`.
3. Operasi Python murni (`ows.py`, daftar dataset/add-on di `catalog.py`, serta `core_engine.py`) langsung dijalankan tanpa menunggu Qt.
4. Setiap operasi registry, canvas, kontrol widget, laporan HTML, atau screenshot dikirim lewat `_runtime.run_on_qt(...)` menggunakan sinyal `Qt.QueuedConnection` ke main thread dan menunggu hasilnya melalui `concurrent.futures.Future`.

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
   └── Jalur Qt Main Thread (Qt.QueuedConnection + Future)
         ▼
   orange_mcp.runtime (Main Thread QApplication + QtWebEngine)
         ├── QtWidgetRegistry        (286 widget di 25 kategori saat 18 add-on terpasang)
         ├── WidgetsScheme           (tambah/hapus node, auto-link channel, simpan .ows)
         ├── WidgetsSignalManager    (tunggu idle, bongkar LazyValue, paginasi Table)
         ├── widget_introspect.py    (settingsHandler, kontrol CallFront, OWReport, graph_writers)
         └── SchemeEditWidget / Qt   (render canvas PNG 2x & capture sinkron WebEngine)
```

---

## Alur Kerja Lengkap (Dari Awal Sampai Output)

Supaya jelas bagaimana seluruh tool bekerja sebagai satu rangkaian, bagian ini mengikuti lima alur penggunaan nyata di dalam `orange-mcp`.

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

### Alur 2: Membongkar Katalog Widget, Dataset, dan Ekosistem Add-on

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

### Streamable HTTP

```bash
orange-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

---

## Daftar Lengkap `37` Tool MCP

### Katalog, Dataset, dan Add-on (`8`)

| Tool | Parameter Utama | Fungsi |
| :--- | :--- | :--- |
| `orange_environment_info` | tidak ada | Mengecek versi Python, Qt, Orange3, seluruh add-on terpasang, dan status workflow aktif |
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
| `orange_close_workflow` | tidak ada | Menutup workflow aktif dan melepas jendela Qt |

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
│   ├── __init__.py          # Versi paket (0.2.0)
│   ├── __main__.py          # Entry point untuk `python -m orange_mcp`
│   ├── _helpers.py          # Helper sanitasi JSON, nama file aman, dan loader Table
│   ├── catalog.py           # Kueri widget registry, dataset, dan pengelola add-on resmi
│   ├── core_engine.py       # Eksekusi headless Orange.data, preprocess, clustering, evaluasi & skrip
│   ├── ows.py               # Parser XML .ows aman (pickletools) & pembaruan path
│   ├── runtime.py           # QApplication di main thread, studio WidgetsScheme & capture DPI tinggi
│   ├── widget_introspect.py # Settings, kontrol Qt, inspeksi sinyal, OWReport & graph_writers
│   └── server.py            # Pendaftaran tool MCP & runner stdio/HTTP
├── tests/
│   ├── test_core_engine.py  # Uji dataset, preprocessing, clustering, evaluasi ML, skrip & add-on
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

Hasil uji terakhir pada Python `3.12.16` dengan `Orange3==3.41.0` dan seluruh `18` add-on resmi terpasang: `11 passed` di [`tests/test_core_engine.py`](tests/test_core_engine.py), [`tests/test_mcp_live.py`](tests/test_mcp_live.py), dan [`tests/test_ows.py`](tests/test_ows.py), termasuk round-trip client stdio yang membangun workflow `File -> PCA -> Scatter Plot` dari awal, membaca sinyal dan tabel, mengekspor CSV serta plot vektor `.svg`, menyusun laporan HTML, dan menyimpan `.ows`.

Dua catatan nyata saat seluruh `18` add-on resmi dijalankan pada Python 3.12:
- Modul `_textable.widgets.OWTextableTreetagger` di dalam `Orange3-Textable` gagal diimpor saat discovery karena paket `treetaggerwrapper` masih memanggil `configparser.SafeConfigParser` (sudah dihapus di Python 3.12). `orangecanvas.registry.discovery` mencatat peringatan dan melewati widget tersebut tanpa mengganggu `20` widget Textable lainnya maupun add-on lain.
- `Orange3-Fairness` mencetak peringatan saat modul opsional `aif360` (`tensorflow`, `fairlearn`, `inFairness`) belum terpasang; algoritma spesifik tersebut tidak aktif sementara widget fairness lainnya tetap berjalan.

---

## Catatan Keamanan

File `.ows` dapat menyimpan state widget berbentuk pickle dan blok kode `Python Script` (`OWPythonScript`). `orange_inspect_ows` hanya mem-parse XML dan memindai opcode pickle tanpa memanggil `pickle.loads()`, jadi periksa selalu `.ows` eksternal dan daftar `python_scripts` sebelum memuatnya lewat `orange_open_workflow`. Perhatikan juga bahwa `orange_configure_widget(python_script=...)` dan `orange_core_run_python` menjalankan kode Python di dalam proses server, sedangkan `orange_install_addon` memasang paket ke environment Python aktif (`allow_official_only=True` membatasi instalasi ke daftar paket di `https://orange.biolab.si/addons/list`).

## Lisensi

MIT. Lihat [LICENSE](LICENSE).
