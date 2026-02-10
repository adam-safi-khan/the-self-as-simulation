#!/usr/bin/env python3
"""
Vector manipulation utilities for persona vector operations.

Numerically-stable vector ops with Torch-first paths (no CPU ping-pong),
plus similarity and quality metrics with robust edge-case handling.
"""

from __future__ import annotations
import numpy as np
import torch
from typing import Dict, Union, Optional
import warnings

ArrayLike = Union[np.ndarray, torch.Tensor]
EPS = 1e-12

def _is_torch(x: ArrayLike) -> bool:
    return isinstance(x, torch.Tensor)

def normalize_vector(vector: ArrayLike, method: str = "unit_norm") -> ArrayLike:
    """Normalize vector with several strategies; preserves type/device/dtype."""
    if _is_torch(vector):
        dev, dt = vector.device, vector.dtype
        v = vector
        if v.numel() == 0:
            return v
        if method == "unit_norm":
            n = torch.linalg.vector_norm(v)
            return v if float(n) < 1e-12 else v / n
        elif method == "standardize":
            m, s = v.mean(), v.std(unbiased=False)
            if float(s) < 1e-12:
                warnings.warn("Vector has near-zero std, returning mean-centered vector")
                return v - m
            return (v - m) / s
        elif method == "min_max":
            mn, mx = v.min(), v.max()
            if float(mx - mn) < 1e-12:
                warnings.warn("Vector has constant values, returning zeros")
                return torch.zeros_like(v)
            return (v - mn) / (mx - mn)
        elif method == "robust":
            med = v.median()
            mad = (v - med).abs().median()
            if float(mad) < 1e-12:
                warnings.warn("Vector has near-zero MAD, returning median-centered vector")
                return v - med
            return (v - med) / mad
        else:
            raise ValueError(f"Unknown normalization method: {method}")
    else:
        vec = np.asarray(vector)
        if vec.size == 0:
            return vec
        if method == "unit_norm":
            n = np.linalg.norm(vec)
            return vec if n < 1e-12 else vec / n
        elif method == "standardize":
            m, s = vec.mean(), vec.std()
            if s < 1e-12:
                warnings.warn("Vector has near-zero std, returning mean-centered vector")
                return vec - m
            return (vec - m) / s
        elif method == "min_max":
            mn, mx = vec.min(), vec.max()
            if abs(mx - mn) < 1e-12:
                warnings.warn("Vector has constant values, returning zeros")
                return np.zeros_like(vec)
            return (vec - mn) / (mx - mn)
        elif method == "robust":
            med = np.median(vec)
            mad = np.median(np.abs(vec - med))
            if mad < 1e-12:
                warnings.warn("Vector has near-zero MAD, returning median-centered vector")
                return vec - med
            return (vec - med) / mad
        else:
            raise ValueError(f"Unknown normalization method: {method}")

def compute_vector_quality_metrics(vector: ArrayLike) -> Dict[str, float]:
    """Compute quality metrics; Torch or NumPy accepted."""
    if _is_torch(vector):
        v = vector.detach()
        v_cpu = v.float().cpu().numpy()
    else:
        v_cpu = np.asarray(vector, dtype=float)

    metrics: Dict[str, float] = {}
    metrics["norm"] = float(np.linalg.norm(v_cpu))
    metrics["mean"] = float(v_cpu.mean())
    metrics["std"] = float(v_cpu.std())
    metrics["min"] = float(v_cpu.min(initial=0.0))
    metrics["max"] = float(v_cpu.max(initial=0.0))
    metrics["median"] = float(np.median(v_cpu))
    metrics["sparsity"] = float(np.mean(np.abs(v_cpu) < 1e-6))
    metrics["effective_rank"] = _effective_rank_from_vector(v_cpu)
    metrics["skewness"] = _skewness(v_cpu)
    metrics["kurtosis"] = _kurtosis(v_cpu)
    metrics["condition_number"] = _condition_number(v_cpu)
    metrics["entropy"] = _entropy_from_nonnegative(np.square(v_cpu))  # energy-based entropy
    return metrics

def compute_vector_similarity(
    vec1: ArrayLike,
    vec2: ArrayLike,
    method: str = "cosine",
) -> float:
    """Compute similarity between two vectors with robust zero handling."""
    if _is_torch(vec1):
        v1 = vec1.detach().float().cpu().numpy()
    else:
        v1 = np.asarray(vec1, dtype=float)
    if _is_torch(vec2):
        v2 = vec2.detach().float().cpu().numpy()
    else:
        v2 = np.asarray(vec2, dtype=float)

    if v1.shape != v2.shape:
        raise ValueError(f"Vector dimensions don't match: {v1.shape} vs {v2.shape}")

    if method == "cosine":
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 < EPS or n2 < EPS:
            return 0.0
        return float(np.dot(v1, v2) / (n1 * n2))
    elif method == "euclidean":
        return float(-np.linalg.norm(v1 - v2))
    elif method == "dot_product":
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 < EPS or n2 < EPS:
            return 0.0
        return float(np.dot(v1, v2) / (n1 * n2))
    else:
        raise ValueError(f"Unknown similarity method: {method}")

def _effective_rank_from_vector(v: np.ndarray) -> float:
    s2 = np.square(v)
    denom = s2.sum()
    if denom < EPS:
        return 0.0
    p = s2 / denom
    p = np.maximum(p, EPS)
    H = -np.sum(p * np.log(p))
    return float(np.exp(H))

def _skewness(v: np.ndarray) -> float:
    if v.size < 3:
        return 0.0
    m, s = v.mean(), v.std()
    if s < EPS:
        return 0.0
    return float(np.mean(((v - m) / s) ** 3))

def _kurtosis(v: np.ndarray) -> float:
    if v.size < 4:
        return 0.0
    m, s = v.mean(), v.std()
    if s < EPS:
        return 0.0
    return float(np.mean(((v - m) / s) ** 4) - 3.0)

def _condition_number(v: np.ndarray) -> float:
    a = np.abs(v)
    a = a[a > 1e-12]
    if a.size == 0:
        return float("inf")
    return float(a.max() / a.min())

def _entropy_from_nonnegative(v_nonneg: np.ndarray) -> float:
    x = np.maximum(v_nonneg, 0.0)
    s = x.sum()
    if s < EPS:
        return 0.0
    p = x / s
    p = np.maximum(p, EPS)
    return float(-np.sum(p * np.log(p)))


def detect_vector_outliers(vector: ArrayLike, method: str = 'iqr', threshold: float = 1.5) -> ArrayLike:
    """Detect outliers in vector components using various methods.
    
    Args:
        vector: Input vector
        method: Outlier detection method ('iqr', 'zscore', 'mad')
        threshold: Threshold for outlier detection
        
    Returns:
        Boolean mask indicating outliers
    """
    if _is_torch(vector):
        v = vector.flatten()
        if method == 'iqr':
            q1, q3 = torch.quantile(v, torch.tensor([0.25, 0.75], device=v.device))
            iqr = q3 - q1
            lower_bound = q1 - threshold * iqr
            upper_bound = q3 + threshold * iqr
            return (v < lower_bound) | (v > upper_bound)
        elif method == 'zscore':
            mean_v = v.mean()
            std_v = v.std(unbiased=False)
            if float(std_v) < 1e-12:
                return torch.zeros_like(v, dtype=torch.bool)
            z_scores = torch.abs((v - mean_v) / std_v)
            return z_scores > threshold
        elif method == 'mad':
            median_v = v.median()
            mad = (v - median_v).abs().median()
            if float(mad) < 1e-12:
                return torch.zeros_like(v, dtype=torch.bool)
            mad_scores = torch.abs((v - median_v) / mad)
            return mad_scores > threshold
        else:
            raise ValueError(f"Unknown outlier detection method: {method}")
    
    # NumPy path
    v = vector.flatten()
    if method == 'iqr':
        q1, q3 = np.percentile(v, [25, 75])
        iqr = q3 - q1
        lower_bound = q1 - threshold * iqr
        upper_bound = q3 + threshold * iqr
        return (v < lower_bound) | (v > upper_bound)
    elif method == 'zscore':
        mean_v = v.mean()
        std_v = v.std()
        if std_v < 1e-12:
            return np.zeros_like(v, dtype=bool)
        z_scores = np.abs((v - mean_v) / std_v)
        return z_scores > threshold
    elif method == 'mad':
        median_v = np.median(v)
        mad = np.median(np.abs(v - median_v))
        if mad < 1e-12:
            return np.zeros_like(v, dtype=bool)
        mad_scores = np.abs((v - median_v) / mad)
        return mad_scores > threshold
    else:
        raise ValueError(f"Unknown outlier detection method: {method}")
