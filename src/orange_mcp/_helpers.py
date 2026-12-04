"""Shared JSON-serialization, path, and Orange Table helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


def safe_filename(text: str) -> str:
    """Sanitize an arbitrary widget title into a portable filename stem."""
    cleaned = re.sub(r"[^\w\-. ]+", "_", text).strip().replace(" ", "_")
    return re.sub(r"_+", "_", cleaned).strip("_") or "widget"


def json_safe(val: Any) -> Any:
    """Recursively convert Orange, Qt, NumPy, and Path objects to JSON-safe values."""
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if isinstance(val, Path):
        return str(val)
    if isinstance(val, dict):
        return {str(k): json_safe(v) for k, v in val.items()}
    if isinstance(val, (list, tuple, set)):
        return [json_safe(v) for v in val]
    if hasattr(val, "abspath"):
        return str(val.abspath)
    if hasattr(val, "item"):
        try:
            return val.item()
        except Exception:
            pass
    if hasattr(val, "name") and type(val).__module__.startswith("Orange"):
        return str(val.name)
    return str(val)


def summarize_table(table: Any, sample_rows: int = 5) -> dict[str, Any]:
    """Return compact schema and sample rows for an ``Orange.data.Table`` or ``Corpus``."""
    dom = table.domain
    attrs = [a.name for a in dom.attributes]
    metas = [m.name for m in dom.metas]
    class_vars = [c.name for c in dom.class_vars]
    rows_preview: list[dict[str, Any]] = []
    preview_cols = list(dom.class_vars) + list(dom.metas[:4]) + list(dom.attributes[:6])
    for i in range(min(sample_rows, len(table))):
        rows_preview.append({v.name: json_safe(table[i, v].value) for v in preview_cols})
    return {
        "row_count": len(table),
        "attribute_count": len(attrs),
        "attributes_sample": attrs[:40],
        "class_vars": class_vars,
        "metas": metas,
        "sample_rows": rows_preview,
    }


def load_table(source: str) -> Any:
    """Load an ``Orange.data.Table`` from a local file path or built-in dataset name."""
    from Orange.data import Table

    candidate = Path(source)
    if candidate.exists():
        return Table.from_file(str(candidate.resolve()))
    return Table(source)
