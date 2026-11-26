from hashlib import sha256
import json
import math
import warnings

import numpy as np
from sklearn.decomposition import FactorAnalysis
from sklearn.exceptions import ConvergenceWarning
from sklearn.preprocessing import StandardScaler

from .constants import SCALE_TOP

SEED = 1084
MIN_PRIMARY_LOADING = 0.45


class UnfitObservation(ValueError):
    pass


def _adjusted(item, raw_value):
    return (SCALE_TOP + 1) - raw_value if item.reversed else raw_value


def _numeric_rows(items, surveys):
    rows = []
    for survey in surveys:
        scores = {answer.item_id: answer.raw_value for answer in survey.marks}
        rows.append([_adjusted(item, scores[item.id]) for item in items])
    return rows


def _model_from_factor(items, scaler, factor, components):
    # 模型参数保留全精度：舍入会把 sklearn 的 1e-12 噪声下限压成 0，导致协方差奇异。
    return {
        "item_ids": [item.id for item in items],
        "reversed": [bool(item.reversed) for item in items],
        "scale_top": SCALE_TOP,
        "mean": [float(value) for value in scaler.mean_],
        "scale": [float(value) for value in scaler.scale_],
        "fa_mean": [float(value) for value in factor.mean_],
        "loadings": [[float(value) for value in row] for row in components],
        "noise_variance": [float(value) for value in factor.noise_variance_],
        "seed": SEED,
    }


def identify_factors(items, surveys):
    numeric = _numeric_rows(items, surveys)
    data = np.asarray(numeric)
    if np.any(np.ptp(data, axis=0) == 0):
        raise UnfitObservation("有条目没有组内变化，无法拟合。请补采不同评分。")
    scaler = StandardScaler().fit(data)
    standardized = scaler.transform(data)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always", ConvergenceWarning)
        factor = FactorAnalysis(n_components=2, rotation="varimax", random_state=SEED,
                                svd_method="lapack", max_iter=1000).fit(standardized)
    if any(issubclass(w.category, ConvergenceWarning) for w in seen):
        raise UnfitObservation("因子估计未收敛，不能据此修订观察表。")
    components = factor.components_.copy()
    for row in components:
        if row[np.argmax(abs(row))] < 0:
            row *= -1
    # Stable display order with the leading item first, independent of sign.
    components = np.asarray(sorted(components, key=lambda row: int(np.argmax(abs(row)))))
    details = []
    for i, (item, load) in enumerate(zip(items, components.T, strict=True)):
        main = int(np.argmax(abs(load))) + 1
        details.append({"item_id": item.id, "code": item.code, "reverse": item.reversed,
                        "loadings": [round(float(value), 4) for value in load],
                        "primary": main, "strong": bool(abs(load[main - 1]) >= MIN_PRIMARY_LOADING),
                        "communality": round(float(sum(load ** 2)), 4),
                        "residual": round(float(factor.noise_variance_[i]), 4)})
    return {"method": "FactorAnalysis / varimax", "dimensions": 2, "seed": SEED,
            "count": len(data), "iterations": int(factor.n_iter_),
            "log_likelihood": round(float(factor.loglike_[-1]), 4),
            "input_sha256": sha256(json.dumps(numeric, separators=(",", ":")).encode()).hexdigest(),
            "model": _model_from_factor(items, scaler, factor, components),
            "items": details}


def score_holdout(model, surveys):
    """用拟合时冻住的标准化和载荷给留验卷算平均对数似然。

    标准化参数、反向计分规则和因子模型都取自拟合报告，不按留验卷重新估计。
    """
    if not surveys:
        raise UnfitObservation("留验侧没有可计分的答卷。")
    item_ids = model["item_ids"]
    reversed_flags = model["reversed"]
    rows = []
    for survey in surveys:
        scores = {answer.item_id: answer.raw_value for answer in survey.marks}
        if any(item_id not in scores for item_id in item_ids):
            raise UnfitObservation("留验答卷缺少拟合模型使用的条目，无法沿用同一模型。")
        rows.append([(SCALE_TOP + 1) - scores[item_id] if reverse else scores[item_id]
                     for item_id, reverse in zip(item_ids, reversed_flags, strict=True)])
    data = np.asarray(rows, dtype=float)
    mean = np.asarray(model["mean"], dtype=float)
    scale = np.asarray(model["scale"], dtype=float)
    if np.any(scale == 0):
        raise UnfitObservation("拟合时的标准化参数退化，无法给留验卷计分。")
    standardized = (data - mean) / scale
    centered = standardized - np.asarray(model["fa_mean"], dtype=float)
    loadings = np.asarray(model["loadings"], dtype=float).T          # items × factors
    noise = np.asarray(model["noise_variance"], dtype=float)
    covariance = loadings @ loadings.T + np.diag(noise)
    sign, log_det = np.linalg.slogdet(covariance)
    if sign <= 0:
        raise UnfitObservation("拟合模型协方差不可逆，无法给留验卷计分。")
    precision = np.linalg.inv(covariance)
    dimension = len(item_ids)
    quadratic = np.einsum("ij,jk,ik->i", centered, precision, centered)
    per_survey = -0.5 * (dimension * math.log(2.0 * math.pi) + log_det + quadratic)
    return {"count": len(rows),
            "mean_log_likelihood": round(float(per_survey.mean()), 4),
            "total_log_likelihood": round(float(per_survey.sum()), 4),
            "item_count": dimension,
            "standardization": "沿用拟合时的均值与标准差"}
