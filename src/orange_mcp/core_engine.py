"""Direct headless Orange3 Python engine for data inspection, preprocessing, ML, and scripting."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
from typing import Any, Callable

from ._helpers import json_safe, load_table, summarize_table


def _column_summary(table: Any, var: Any, role: str, compute_stats: bool) -> dict[str, Any]:
    import numpy as np

    entry: dict[str, Any] = {
        "name": var.name,
        "role": role,
        "type": (
            "continuous"
            if var.is_continuous
            else "discrete"
            if var.is_discrete
            else "string"
            if var.is_string
            else "time"
        ),
    }
    if var.is_discrete:
        entry["values"] = list(var.values)

    if not compute_stats:
        return entry

    try:
        col = table.get_column(var)
    except Exception:
        return entry

    if var.is_continuous:
        arr = np.asarray(col, dtype=float)
        missing = int(np.isnan(arr).sum())
        valid = arr[~np.isnan(arr)]
        entry["missing"] = missing
        if valid.size:
            entry["min"] = float(np.min(valid))
            entry["max"] = float(np.max(valid))
            entry["mean"] = float(np.mean(valid))
            entry["median"] = float(np.median(valid))
            entry["std"] = float(np.std(valid))
    elif var.is_discrete:
        arr = np.asarray(col, dtype=float)
        missing = int(np.isnan(arr).sum())
        entry["missing"] = missing
        counts = {
            label: int((arr == idx).sum())
            for idx, label in enumerate(var.values)
        }
        entry["value_counts"] = counts
    return entry


def inspect_dataset(source: str, sample_rows: int = 10, compute_stats: bool = True) -> dict[str, Any]:
    """Load a local dataset file or built-in Orange dataset and summarize columns & statistics."""
    table = load_table(source)
    dom = table.domain
    columns: list[dict[str, Any]] = []
    for attr in dom.attributes:
        columns.append(_column_summary(table, attr, "feature", compute_stats))
    for cls in dom.class_vars:
        columns.append(_column_summary(table, cls, "target", compute_stats))
    for meta in dom.metas:
        columns.append(_column_summary(table, meta, "meta", compute_stats))

    summary = summarize_table(table, sample_rows=sample_rows)
    return {
        "source": source,
        "row_count": summary["row_count"],
        "feature_count": len(dom.attributes),
        "target_count": len(dom.class_vars),
        "meta_count": len(dom.metas),
        "is_sparse": bool(table.is_sparse()),
        "columns": columns,
        "sample_rows": summary["sample_rows"],
    }


def _build_preprocessor(step: str | dict[str, Any]) -> Any:
    from Orange import preprocess as pp
    from Orange.preprocess import discretize, impute

    if isinstance(step, str):
        name, params = step, {}
    else:
        name = str(step.get("name") or step.get("step") or "")
        params = dict(step.get("params") or {k: v for k, v in step.items() if k not in {"name", "step"}})

    key = name.strip().lower().replace("-", "_")

    norm_map = {
        "sd": pp.Normalize.NormalizeBySD,
        "std": pp.Normalize.NormalizeBySD,
        "span": pp.Normalize.NormalizeBySpan,
    }
    cont_map = {
        "indicators": pp.Continuize.Indicators,
        "first_as_base": pp.Continuize.FirstAsBase,
        "frequent_as_base": pp.Continuize.FrequentAsBase,
        "as_ordinal": pp.Continuize.AsOrdinal,
        "as_normalized_ordinal": pp.Continuize.AsNormalizedOrdinal,
        "remove": pp.Continuize.Remove,
    }
    disc_map = {
        "equal_freq": discretize.EqualFreq,
        "equal_width": discretize.EqualWidth,
        "entropy_mdl": discretize.EntropyMDL,
    }
    impute_map = {
        "average": impute.Average,
        "mean": impute.Average,
        "median": lambda: pp.SklImpute(strategy="median"),
        "most_frequent": lambda: pp.SklImpute(strategy="most_frequent"),
        "drop": impute.DropInstances,
    }

    builders: dict[str, Callable[[dict[str, Any]], Any]] = {
        "impute": lambda p: (
            impute_map[str(p.get("method", "average")).lower()]()
            if str(p.get("method", "average")).lower() in {"median", "most_frequent"}
            else pp.Impute(method=impute_map.get(str(p.get("method", "average")).lower(), impute.Average)())
        ),
        "continuize": lambda p: pp.Continuize(
            zero_based=bool(p.get("zero_based", True)),
            multinomial_treatment=cont_map.get(
                str(p.get("treatment", "indicators")).lower(),
                pp.Continuize.Indicators,
            ),
        ),
        "normalize": lambda p: pp.Normalize(
            norm_type=norm_map.get(str(p.get("norm_type", "sd")).lower(), pp.Normalize.NormalizeBySD),
            zero_based=bool(p.get("zero_based", True)),
            center=bool(p.get("center", True)),
        ),
        "discretize": lambda p: pp.Discretize(
            method=disc_map.get(str(p.get("method", "equal_freq")).lower(), discretize.EqualFreq)(
                **(
                    {"n": int(p["n"])}
                    if "n" in p and str(p.get("method", "equal_freq")).lower() != "entropy_mdl"
                    else {}
                )
            ),
        ),
        "remove_constant": lambda _p: pp.RemoveConstant(),
        "remove_nan_rows": lambda _p: pp.RemoveNaNRows(),
        "remove_nan_columns": lambda p: pp.RemoveNaNColumns(threshold=p.get("threshold")),
        "select_best_features": lambda p: pp.SelectBestFeatures(k=int(p.get("k", 10))),
        "project_pca": lambda p: pp.ProjectPCA(n_components=p.get("n_components")),
        "randomize": lambda p: pp.Randomize(rand_seed=p.get("seed")),
    }
    if key not in builders:
        raise ValueError(f"Unknown preprocessor {name!r}. Supported: {sorted(builders)}")
    return builders[key](params)


def preprocess_dataset(
    source: str,
    steps: list[str | dict[str, Any]],
    output_path: str | None = None,
    sample_rows: int = 5,
) -> dict[str, Any]:
    """Run Orange's ``PreprocessorList`` pipeline on a dataset and optionally save it."""
    from Orange.preprocess import PreprocessorList

    table = load_table(source)
    preprocessors = [_build_preprocessor(step) for step in steps]
    out_table = PreprocessorList(preprocessors)(table)

    saved_path: str | None = None
    if output_path:
        out = Path(output_path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out_table.save(str(out))
        saved_path = str(out)

    return {
        "source": source,
        "steps_applied": [repr(p) for p in preprocessors],
        "input_shape": [len(table), len(table.domain.attributes)],
        "output_shape": [len(out_table), len(out_table.domain.attributes)],
        "saved_path": saved_path,
        **summarize_table(out_table, sample_rows=sample_rows),
    }


def _resolve_learner(spec: str | dict[str, Any], is_regression: bool) -> tuple[str, Any]:
    from Orange import classification, modelling, regression

    if isinstance(spec, str):
        name, params = spec, {}
    else:
        name = str(spec.get("name") or spec.get("learner") or "")
        params = dict(spec.get("params") or {k: v for k, v in spec.items() if k not in {"name", "learner"}})

    key = name.strip().lower().replace(" ", "_").replace("-", "_")

    unified: dict[str, Callable[[dict[str, Any]], Any]] = {
        "random_forest": lambda p: modelling.RandomForestLearner(**p),
        "gradient_boosting": lambda p: modelling.GBLearner(**p),
        "gb": lambda p: modelling.GBLearner(**p),
        "tree": lambda p: modelling.TreeLearner(**p),
        "knn": lambda p: modelling.KNNLearner(**p),
        "svm": lambda p: modelling.SVMLearner(**p),
        "linear_svm": lambda p: modelling.LinearSVMLearner(**p),
        "neural_network": lambda p: modelling.NNLearner(**p),
        "nn": lambda p: modelling.NNLearner(**p),
        "sgd": lambda p: modelling.SGDLearner(**p),
        "adaboost": lambda p: modelling.SklAdaBoostLearner(**p),
        "constant": lambda p: modelling.ConstantLearner(**p),
    }
    cls_only: dict[str, Callable[[dict[str, Any]], Any]] = {
        "logistic_regression": lambda p: classification.LogisticRegressionLearner(**p),
        "naive_bayes": lambda p: classification.NaiveBayesLearner(**p),
        "majority": lambda p: classification.MajorityLearner(**p),
        "cn2": lambda p: classification.CN2Learner(**p),
        "softmax_regression": lambda p: classification.SoftmaxRegressionLearner(**p),
    }
    reg_only: dict[str, Callable[[dict[str, Any]], Any]] = {
        "linear_regression": lambda p: regression.LinearRegressionLearner(**p),
        "ridge": lambda p: regression.RidgeRegressionLearner(**p),
        "lasso": lambda p: regression.LassoRegressionLearner(**p),
        "elastic_net": lambda p: regression.ElasticNetLearner(**p),
        "pls": lambda p: regression.PLSRegressionLearner(**p),
        "mean": lambda p: regression.MeanLearner(**p),
    }

    pool = {**unified, **(reg_only if is_regression else cls_only)}
    if key not in pool:
        raise ValueError(f"Unsupported learner {name!r}. Supported: {sorted(pool)}")
    learner = pool[key](params)
    learner.name = str(params.get("label") or name)
    return learner.name, learner


def evaluate_models(
    source: str,
    learners: list[str | dict[str, Any]],
    sampling: str = "cross_validation",
    cv_folds: int = 5,
    train_size: float = 0.66,
    repeats: int = 10,
    stratified: bool = True,
    test_source: str | None = None,
) -> dict[str, Any]:
    """Train and evaluate Orange classification or regression models without GUI overhead."""
    from Orange import evaluation

    data = load_table(source)
    if data.domain.class_var is None:
        raise ValueError("Dataset must have a target/class variable (`class_var`) for evaluation.")

    is_reg = bool(data.domain.class_var.is_continuous)
    built = [_resolve_learner(spec, is_regression=is_reg) for spec in learners]
    names = [n for n, _ in built]
    learner_objs = [l for _, l in built]

    samp_key = sampling.strip().lower().replace("-", "_")
    if samp_key == "cross_validation":
        res = evaluation.CrossValidation(k=cv_folds, stratified=stratified)(data, learner_objs)
    elif samp_key == "shuffle_split":
        res = evaluation.ShuffleSplit(
            n_resamples=repeats, train_size=train_size, stratified=stratified
        )(data, learner_objs)
    elif samp_key == "leave_one_out":
        res = evaluation.LeaveOneOut()(data, learner_objs)
    elif samp_key == "test_on_train":
        res = evaluation.TestOnTrainingData()(data, learner_objs)
    elif samp_key == "test_on_test":
        if not test_source:
            raise ValueError("test_source is required when sampling='test_on_test'.")
        test_data = load_table(test_source)
        res = evaluation.TestOnTestData()(data, test_data, learner_objs)
    else:
        raise ValueError(
            "sampling must be one of cross_validation, shuffle_split, leave_one_out, test_on_train, test_on_test."
        )

    rows: list[dict[str, Any]] = []
    if is_reg:
        metric_fns = [
            ("MSE", evaluation.MSE),
            ("RMSE", evaluation.RMSE),
            ("MAE", evaluation.MAE),
            ("R2", evaluation.R2),
            ("SMAPE", evaluation.SMAPE),
        ]
        computed = {mname: fn(res) for mname, fn in metric_fns}
        for i, lname in enumerate(names):
            rows.append({"Model": lname, **{m: float(computed[m][i]) for m in computed}})
    else:
        n_classes = len(data.domain.class_var.values)
        avg = "binary" if n_classes == 2 else "weighted"
        computed_cls: dict[str, Any] = {
            "CA": evaluation.CA(res),
            "AUC": evaluation.AUC(res),
            "F1": evaluation.F1(res, average=avg),
            "Prec": evaluation.Precision(res, average=avg),
            "Recall": evaluation.Recall(res, average=avg),
            "MCC": evaluation.MatthewsCorrCoefficient(res),
        }
        try:
            computed_cls["LogLoss"] = evaluation.LogLoss(res)
        except Exception:
            pass
        for i, lname in enumerate(names):
            rows.append({"Model": lname, **{m: float(computed_cls[m][i]) for m in computed_cls}})

    return {
        "source": source,
        "task_type": "regression" if is_reg else "classification",
        "target": data.domain.class_var.name,
        "sampling": samp_key,
        "row_count": len(data),
        "scores": rows,
        "failed": [str(x) for x in getattr(res, "failed", []) if x],
    }


def run_unsupervised(
    source: str,
    method: str,
    params: dict[str, Any] | None = None,
    output_path: str | None = None,
    sample_rows: int = 10,
) -> dict[str, Any]:
    """Run Orange projection, clustering, or distance matrix algorithms headlessly."""
    from Orange import clustering, distance, projection

    data = load_table(source)
    p = dict(params or {})
    key = method.strip().lower().replace("-", "_")

    projections: dict[str, Callable[[dict[str, Any]], Any]] = {
        "pca": lambda kw: projection.PCA(**kw),
        "tsne": lambda kw: projection.TSNE(**kw),
        "mds": lambda kw: projection.MDS(**kw),
        "isomap": lambda kw: projection.Isomap(**kw),
        "lda": lambda kw: projection.LDA(**kw),
        "truncated_svd": lambda kw: projection.TruncatedSVD(**kw),
        "sparse_pca": lambda kw: projection.SparsePCA(**kw),
    }
    clusterers: dict[str, Callable[[dict[str, Any]], Any]] = {
        "kmeans": lambda kw: clustering.KMeans(**kw),
        "dbscan": lambda kw: clustering.DBSCAN(**kw),
        "hierarchical": lambda kw: clustering.HierarchicalClustering(**kw),
        "louvain": lambda kw: clustering.Louvain(**kw),
    }
    distances: dict[str, Any] = {
        "euclidean": distance.Euclidean,
        "manhattan": distance.Manhattan,
        "cosine": distance.Cosine,
        "pearson": distance.PearsonR,
        "spearman": distance.SpearmanR,
        "jaccard": distance.Jaccard,
        "hamming": distance.Hamming,
        "mahalanobis": distance.Mahalanobis,
    }

    if key in projections:
        model = projections[key](p)(data)
        out_table = model(data)
        saved_path = None
        if output_path:
            out = Path(output_path).resolve()
            out.parent.mkdir(parents=True, exist_ok=True)
            out_table.save(str(out))
            saved_path = str(out)
        extra: dict[str, Any] = {}
        if hasattr(model, "explained_variance_ratio_"):
            extra["explained_variance_ratio"] = [float(x) for x in model.explained_variance_ratio_]
        return {
            "kind": "projection",
            "method": key,
            "saved_path": saved_path,
            **extra,
            **summarize_table(out_table, sample_rows=sample_rows),
        }

    if key in clusterers:
        import numpy as np

        clusterer = clusterers[key](p)
        out: dict[str, Any] = {"kind": "clustering", "method": key, "row_count": len(data)}
        if key == "hierarchical":
            mat = distance.Euclidean(data)
            labels_arr = clusterer.fit_predict(mat)
        else:
            labels_arr = clusterer(data)
            if key == "kmeans" and hasattr(clusterer, "fit_storage"):
                fitted = clusterer.fit_storage(data)
                if hasattr(fitted, "projector") and hasattr(fitted.projector, "inertia_"):
                    out["inertia"] = float(fitted.projector.inertia_)

        labels = [int(x) for x in np.asarray(labels_arr).tolist()]
        counts: dict[str, int] = {}
        for lbl in labels:
            counts[str(lbl)] = counts.get(str(lbl), 0) + 1
        out["cluster_counts"] = counts
        out["sample_labels"] = labels[:sample_rows]
        if len(set(labels)) >= 2 and len(data) >= 3:
            try:
                from sklearn.metrics import silhouette_score

                out["silhouette"] = float(silhouette_score(np.nan_to_num(data.X), labels))
            except Exception:
                pass
        return out

    if key in distances:
        metric = distances[key]
        matrix = metric(data, axis=int(p.get("axis", 1)))
        saved_path = None
        if output_path:
            dest = Path(output_path).resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            matrix.save(str(dest))
            saved_path = str(dest)
        return {
            "kind": "distance",
            "method": key,
            "shape": list(matrix.shape),
            "labels_sample": [str(x) for x in list(getattr(matrix, "row_items", ()) or ())[:20]],
            "saved_path": saved_path,
        }

    supported = sorted([*projections, *clusterers, *distances])
    raise ValueError(f"Unknown unsupervised method {method!r}. Supported: {supported}")


def run_orange_python(
    code: str,
    source: str | None = None,
    sample_rows: int = 10,
) -> dict[str, Any]:
    """Execute custom Python script with Orange3 modules and optional dataset preloaded."""
    import numpy as np
    import Orange

    data = load_table(source) if source else None
    namespace: dict[str, Any] = {
        "Orange": Orange,
        "Table": Orange.data.Table,
        "Domain": Orange.data.Domain,
        "np": np,
        "data": data,
        "in_data": data,
        "out_data": None,
        "result": None,
    }
    stdout_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf):
        exec(compile(code, "<orange_mcp_script>", "exec"), namespace)

    payload: dict[str, Any] = {
        "stdout": stdout_buf.getvalue(),
        "result": json_safe(namespace.get("result")),
    }
    out_data = namespace.get("out_data")
    if out_data is not None and hasattr(out_data, "domain"):
        payload["out_data"] = summarize_table(out_data, sample_rows=sample_rows)
    return payload
