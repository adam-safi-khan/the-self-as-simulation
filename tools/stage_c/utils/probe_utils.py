#!/usr/bin/env python3
"""
Linear probe training utilities for vector validation.

Implements cross-validated linear probe training for vector quality assessment.
Provides comprehensive evaluation metrics and statistical analysis for
separability and steering effectiveness validation.
"""

from __future__ import annotations
import numpy as np
import logging
from typing import Dict, List, Any, Optional, Tuple

from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    roc_auc_score,
    accuracy_score,
    precision_score,
    recall_score,
    f1_score,
    average_precision_score,
)
from sklearn.model_selection import StratifiedKFold, cross_validate
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from scipy import stats as spstats

EPS = 1e-12

def _as_int_labels(y: np.ndarray) -> np.ndarray:
    y = np.asarray(y)
    # Robustly map arbitrary binary labels to {0,1}
    uniq = np.unique(y)
    if len(uniq) != 2:
        raise ValueError(f"Need binary labels; got classes {uniq}")
    # Map smallest to 0, largest to 1
    mapping = {uniq[0]: 0, uniq[-1]: 1}
    return np.vectorize(mapping.get)(y)

def train_linear_probe_cv(
    X: np.ndarray,
    y: np.ndarray,
    cv_folds: int = 5,
    random_state: int = 42,
    logger: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """
    Train a cross-validated linear probe with **no data leakage**.
    All scaling is inside a sklearn Pipeline so each fold fits scaler on train only.
    """
    if logger is None:
        logger = logging.getLogger(__name__)

    X = np.asarray(X)
    y = _as_int_labels(np.asarray(y))

    if X.ndim != 2:
        raise ValueError(f"X must be 2D [n_samples, n_features], got shape {X.shape}")
    if X.shape[0] != y.shape[0]:
        raise ValueError(f"X and y length mismatch: {X.shape[0]} vs {y.shape[0]}")

    # Class balance
    counts = np.bincount(y)
    if len(counts) < 2 or min(counts) == 0:
        raise ValueError("Both classes must be present with at least 1 sample.")
    class_ratio = float(min(counts) / max(counts))
    if class_ratio < 0.1:
        logger.warning(f"Severe class imbalance detected: ratio={class_ratio:.3f}")

    results: Dict[str, Any] = {
        "n_samples": int(X.shape[0]),
        "n_features": int(X.shape[1]),
        "class_distribution": counts.tolist(),
        "class_ratio": class_ratio,
    }

    cv = StratifiedKFold(n_splits=cv_folds, shuffle=True, random_state=random_state)

    pipe = make_pipeline(
        StandardScaler(with_mean=True, with_std=True),
        LogisticRegression(
            random_state=random_state,
            max_iter=2000,
            class_weight="balanced" if class_ratio < 0.3 else None,
            solver="saga",   # robust and scalable
            penalty="l2",
        ),
    )

    # Cross-validate multiple metrics without leakage
    scoring = {
        "roc_auc": "roc_auc",
        "accuracy": "accuracy",
        "f1": "f1",
        "ap": "average_precision",
    }
    cv_out = cross_validate(pipe, X, y, cv=cv, scoring=scoring, return_estimator=True)

    def _summary(key: str) -> Dict[str, float | List[float]]:
        scores = np.asarray(cv_out[f"test_{key}"])
        return {
            "scores": scores.tolist(),
            "mean": float(scores.mean()),
            "std": float(scores.std(ddof=1)) if len(scores) > 1 else 0.0,
            "ci_lower": float(np.percentile(scores, 2.5)),
            "ci_upper": float(np.percentile(scores, 97.5)),
        }

    cv_scores = {k: _summary(k) for k in scoring.keys()}

    # Fold-by-fold detailed predictions for an overall aggregation
    fold_results: List[Dict[str, float]] = []
    y_true_all, y_pred_all, y_proba_all = [], [], []

    for fold_idx, (est, (train_idx, val_idx)) in enumerate(zip(cv_out["estimator"], cv.split(X, y))):
        X_val, y_val = X[val_idx], y[val_idx]
        y_pred = est.predict(X_val)
        # predict_proba is guaranteed for LogisticRegression
        y_proba = est.predict_proba(X_val)[:, 1]

        fold_metrics = {
            "fold": int(fold_idx),
            "train_size": int(len(train_idx)),
            "val_size": int(len(val_idx)),
            "accuracy": float(accuracy_score(y_val, y_pred)),
            "precision": float(precision_score(y_val, y_pred, zero_division=0)),
            "recall": float(recall_score(y_val, y_pred, zero_division=0)),
            "f1": float(f1_score(y_val, y_pred, zero_division=0)),
            "auc": float(roc_auc_score(y_val, y_proba)),
            "ap": float(average_precision_score(y_val, y_proba)),
        }
        fold_results.append(fold_metrics)
        y_true_all.extend(y_val.tolist())
        y_pred_all.extend(y_pred.tolist())
        y_proba_all.extend(y_proba.tolist())

    y_true_all = np.asarray(y_true_all)
    y_pred_all = np.asarray(y_pred_all)
    y_proba_all = np.asarray(y_proba_all)

    overall_metrics = {
        "accuracy": float(accuracy_score(y_true_all, y_pred_all)),
        "precision": float(precision_score(y_true_all, y_pred_all, zero_division=0)),
        "recall": float(recall_score(y_true_all, y_pred_all, zero_division=0)),
        "f1": float(f1_score(y_true_all, y_pred_all, zero_division=0)),
        "auc": float(roc_auc_score(y_true_all, y_proba_all)),
        "ap": float(average_precision_score(y_true_all, y_proba_all)),
    }

    # Statistical significance of AUC > 0.5 across folds
    try:
        auc_scores = np.asarray(cv_scores["roc_auc"]["scores"])
        t_stat, p_val = spstats.ttest_1samp(auc_scores, 0.5)
        cohens_d = float((auc_scores.mean() - 0.5) / (auc_scores.std(ddof=1) + EPS)) if len(auc_scores) > 1 else 0.0
        significance_test = {
            "t_statistic": float(t_stat),
            "p_value": float(p_val),
            "significant_at_05": bool(p_val < 0.05),
            "significant_at_01": bool(p_val < 0.01),
            "cohens_d": cohens_d,
            "effect_size_interpretation": _interpret_effect_size(cohens_d),
        }
    except Exception as e:
        logger.warning(f"Significance test failed: {e}")
        significance_test = {
            "t_statistic": 0.0,
            "p_value": 1.0,
            "significant_at_05": False,
            "significant_at_01": False,
            "cohens_d": 0.0,
            "effect_size_interpretation": "negligible",
        }

    # Fit on full data for coefficient inspection
    pipe.fit(X, y)
    lr = pipe.named_steps["logisticregression"]
    weights = lr.coef_[0]
    intercept = float(lr.intercept_[0])
    weights_norm = float(np.linalg.norm(weights, ord=2))

    feature_importance = _analyze_feature_importance(weights)

    return {
        "n_samples": results["n_samples"],
        "n_features": results["n_features"],
        "class_distribution": results["class_distribution"],
        "class_ratio": results["class_ratio"],
        "cv_scores": cv_scores,
        "fold_results": fold_results,
        "overall_metrics": overall_metrics,
        "significance_test": significance_test,
        "model_coefficients": {
            "weights": weights.tolist(),
            "intercept": intercept,
            "weights_norm": weights_norm,
        },
        "feature_importance": feature_importance,
    }


def compute_separability_metrics(
    pos_activations: np.ndarray,
    neg_activations: np.ndarray,
    logger: Optional[logging.Logger] = None,
) -> Dict[str, float]:
    """Compute separability metrics between positive and negative activations."""
    if logger is None:
        logger = logging.getLogger(__name__)

    P = np.asarray(pos_activations)
    N = np.asarray(neg_activations)
    if P.ndim != 2 or N.ndim != 2 or P.shape[1] != N.shape[1]:
        raise ValueError(f"Expect two [n, d] arrays with same d; got {P.shape} vs {N.shape}")

    d = P.shape[1]
    metrics: Dict[str, float] = {}

    pos_mean, neg_mean = P.mean(axis=0), N.mean(axis=0)
    mean_diff = pos_mean - neg_mean
    metrics["mean_difference_norm"] = float(np.linalg.norm(mean_diff))

    # Cohen's d per-dim (pooled variance)
    pv = P.var(axis=0, ddof=1)
    nv = N.var(axis=0, ddof=1)
    pooled = ((len(P) - 1) * pv + (len(N) - 1) * nv) / max(len(P) + len(N) - 2, 1)
    pooled = np.maximum(pooled, EPS)
    coh_d = np.abs(mean_diff) / np.sqrt(pooled)
    metrics["cohens_d_mean"] = float(np.mean(coh_d))
    metrics["cohens_d_max"] = float(np.max(coh_d))
    metrics["cohens_d_std"] = float(np.std(coh_d, ddof=1))

    # Mahalanobis with stable inverse (small ridge)
    try:
        allX = np.vstack([P, N])
        C = np.cov(allX.T) + np.eye(d) * 1e-6
        invC = np.linalg.inv(C)
        mahal = float(np.sqrt(mean_diff.T @ invC @ mean_diff))
        metrics["mahalanobis_distance"] = mahal
    except Exception as e:
        logger.warning(f"Mahalanobis failed: {e}")
        metrics["mahalanobis_distance"] = 0.0

    # Bhattacharyya with slogdet for stability
    try:
        Cp = np.cov(P.T) + np.eye(d) * 1e-6
        Cn = np.cov(N.T) + np.eye(d) * 1e-6
        Cavg = 0.5 * (Cp + Cn)
        # term1
        term1 = 0.125 * (mean_diff.T @ np.linalg.inv(Cavg) @ mean_diff)
        # term2 using slogdet
        sign_avg, logdet_avg = np.linalg.slogdet(Cavg)
        sign_p, logdet_p = np.linalg.slogdet(Cp)
        sign_n, logdet_n = np.linalg.slogdet(Cn)
        if sign_avg <= 0 or sign_p <= 0 or sign_n <= 0:
            raise ValueError("Non-positive-definite covariance in slogdet.")
        term2 = 0.5 * (logdet_avg - 0.5 * (logdet_p + logdet_n))
        metrics["bhattacharyya_distance"] = float(term1 + term2)
    except Exception as e:
        logger.warning(f"Bhattacharyya failed: {e}")
        metrics["bhattacharyya_distance"] = 0.0

    # “Wasserstein” proxy: per-dim 1D Earth Mover's Distance averaged
    try:
        from scipy.stats import wasserstein_distance
        Ws = [wasserstein_distance(P[:, i], N[:, i]) for i in range(d)]
        metrics["wasserstein_mean_distance"] = float(np.mean(Ws))
    except Exception as e:
        logger.warning(f"Wasserstein failed: {e}")
        metrics["wasserstein_mean_distance"] = float(np.mean(np.abs(pos_mean - neg_mean)))

    return metrics


def _interpret_effect_size(cohens_d: float) -> str:
    ad = abs(cohens_d)
    if ad < 0.2:
        return "negligible"
    if ad < 0.5:
        return "small"
    if ad < 0.8:
        return "medium"
    return "large"


def _analyze_feature_importance(weights: np.ndarray) -> Dict[str, Any]:
    """Analyze feature importance from logistic-regression coefficients (absolute value)."""
    w = np.asarray(weights)
    aw = np.abs(w)
    order = np.argsort(aw)
    return {
        "max_coefficient": float(aw.max(initial=0.0)),
        "mean_coefficient": float(aw.mean() if aw.size else 0.0),
        "std_coefficient": float(aw.std(ddof=1) if aw.size > 1 else 0.0),
        "coefficient_sparsity": float(np.mean(aw < 1e-6) if aw.size else 1.0),
        "top_10_features": order[-10:].tolist() if aw.size else [],
        "coefficient_distribution": {
            "q25": float(np.percentile(aw, 25)) if aw.size else 0.0,
            "q50": float(np.percentile(aw, 50)) if aw.size else 0.0,
            "q75": float(np.percentile(aw, 75)) if aw.size else 0.0,
            "q95": float(np.percentile(aw, 95)) if aw.size else 0.0,
        },
    }
