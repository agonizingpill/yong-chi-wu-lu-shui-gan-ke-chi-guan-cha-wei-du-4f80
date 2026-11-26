"""冻结模型计分的口径回归：留验平均对数似然必须与 sklearn 原生 score_samples 一致。"""
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from sklearn.decomposition import FactorAnalysis

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pool.factor_math import identify_factors, score_holdout


def _items():
    return [SimpleNamespace(id=i + 1, code=f"CW-0{i + 1}", reversed=(i in (2, 5))) for i in range(6)]


def _rows(items, n, seed, shift=0.0):
    rng = np.random.default_rng(seed)
    rows = []
    for _ in range(n):
        f1, f2 = rng.normal(0, 1 + shift), rng.normal(0, 1 + shift)
        marks = []
        for i, item in enumerate(items):
            base = f1 if i < 3 else f2
            value = int(np.clip(round(3 + 0.9 * base + rng.normal(0, 0.7)), 1, 5))
            marks.append(SimpleNamespace(item_id=item.id, raw_value=value))
        rows.append(SimpleNamespace(marks=marks))
    return rows


def _design(items, surveys, model):
    data = []
    for survey in surveys:
        scores = {a.item_id: a.raw_value for a in survey.marks}
        data.append([(6 - scores[it.id]) if it.reversed else scores[it.id] for it in items])
    return (np.asarray(data, dtype=float) - np.asarray(model["mean"])) / np.asarray(model["scale"])


def test_holdout_score_matches_sklearn_frozen_model():
    items = _items()
    findings = identify_factors(items, _rows(items, 40, seed=11))
    held = _rows(items, 24, seed=99, shift=0.2)
    result = score_holdout(findings["model"], held)

    model = findings["model"]
    sklearn_model = FactorAnalysis(n_components=2, rotation="varimax", random_state=1084, svd_method="lapack")
    sklearn_model.components_ = np.asarray(model["loadings"])
    sklearn_model.noise_variance_ = np.asarray(model["noise_variance"])
    sklearn_model.mean_ = np.asarray(model["fa_mean"])
    expected = sklearn_model.score_samples(_design(items, held, model))

    assert abs(float(expected.mean()) - result["mean_log_likelihood"]) < 1e-3
    assert result["count"] == len(held)


def test_fit_is_reproducible_with_fixed_seed():
    items = _items()
    first = identify_factors(items, _rows(items, 40, seed=5))
    second = identify_factors(items, _rows(items, 40, seed=5))
    assert first["input_sha256"] == second["input_sha256"]
    assert first["log_likelihood"] == second["log_likelihood"]
