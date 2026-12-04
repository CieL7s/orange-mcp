"""Unit tests for headless Orange3 Python core engine and dataset/addon discovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from orange_mcp import catalog, core_engine


def test_list_and_fetch_builtin_dataset(tmp_path: Path) -> None:
    ds_list = catalog.list_datasets(include_remote=False, search="iris")
    ids = {d["id"] for d in ds_list["builtin_datasets"]}
    assert "iris" in ids

    exported = tmp_path / "iris_copy.csv"
    res = catalog.fetch_dataset("iris", output_path=str(exported), sample_rows=3)
    assert res["row_count"] == 150
    assert exported.is_file()
    assert len(res["sample_rows"]) == 3


def test_core_inspect_and_preprocess_dataset(tmp_path: Path) -> None:
    insp = core_engine.inspect_dataset("iris", sample_rows=4, compute_stats=True)
    assert insp["row_count"] == 150
    assert insp["feature_count"] == 4
    assert insp["target_count"] == 1
    assert any(c["name"] == "iris" and c["role"] == "target" for c in insp["columns"])

    out_tab = tmp_path / "iris_pca.tab"
    prep = core_engine.preprocess_dataset(
        "iris",
        steps=["impute", {"name": "normalize", "norm_type": "sd"}, {"name": "project_pca", "n_components": 2}],
        output_path=str(out_tab),
    )
    assert prep["input_shape"] == [150, 4]
    assert prep["output_shape"] == [150, 2]
    assert out_tab.is_file()


def test_core_unsupervised_and_evaluation(tmp_path: Path) -> None:
    pca_res = core_engine.run_unsupervised("iris", method="pca", params={"n_components": 2})
    assert pca_res["kind"] == "projection"
    assert pca_res["attribute_count"] == 2
    assert len(pca_res["explained_variance_ratio"]) == 2

    km_res = core_engine.run_unsupervised("iris", method="kmeans", params={"n_clusters": 3})
    assert km_res["kind"] == "clustering"
    assert sum(km_res["cluster_counts"].values()) == 150
    assert "inertia" in km_res and "silhouette" in km_res

    hc_res = core_engine.run_unsupervised("iris", method="hierarchical", params={"n_clusters": 3})
    assert hc_res["kind"] == "clustering"
    assert sum(hc_res["cluster_counts"].values()) == 150

    dist_path = tmp_path / "iris.dst"
    dist_res = core_engine.run_unsupervised("iris", method="euclidean", params={"axis": 1}, output_path=str(dist_path))
    assert dist_res["kind"] == "distance"
    assert dist_res["shape"] == [150, 150]
    assert dist_path.is_file()

    cls_eval = core_engine.evaluate_models(
        "iris",
        learners=["logistic_regression", "random_forest"],
        sampling="cross_validation",
        cv_folds=3,
    )
    assert cls_eval["task_type"] == "classification"
    assert len(cls_eval["scores"]) == 2
    assert all(row["CA"] > 0.85 for row in cls_eval["scores"])

    reg_eval = core_engine.evaluate_models(
        "housing",
        learners=["linear_regression", "random_forest"],
        sampling="cross_validation",
        cv_folds=3,
    )
    assert reg_eval["task_type"] == "regression"
    assert all("R2" in row and "RMSE" in row for row in reg_eval["scores"])


def test_core_run_python() -> None:
    res = core_engine.run_orange_python(
        code="print('rows=', len(data)); result = {'classes': list(data.domain.class_var.values)}; out_data = data[:5]",
        source="iris",
        sample_rows=2,
    )
    assert "rows= 150" in res["stdout"]
    assert res["result"]["classes"] == ["Iris-setosa", "Iris-versicolor", "Iris-virginica"]
    assert res["out_data"]["row_count"] == 5


def test_list_addons_detects_installed_packages() -> None:
    addons = catalog.list_addons(include_official_registry=False)
    names = {p["name"].lower() for p in addons["installed_packages"]}
    assert "orange3" in names
    assert "orange3-text" in names


def test_install_addon_rejects_unofficial_when_restricted() -> None:
    with pytest.raises(ValueError, match="official add-on list"):
        catalog.install_addon(["definitely-not-an-official-orange-pkg"], allow_official_only=True)
