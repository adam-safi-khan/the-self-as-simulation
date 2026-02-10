#!/usr/bin/env python3
"""
Shared vector loading utilities with robust filename resolution.

Resolves persona vectors saved under several naming conventions by
trying a canonical-first, method-suffixed fallback order.

Preference order (first match wins):
  1) {persona}_pos_layer{L}.npy                 # some Stage C tools expect this
  2) {persona}_L{L}.npy                         # canonical, no method suffix
  3) {persona}_L{L}_mean_diff.npy               # default extractor
  4) {persona}_L{L}_whitened_mean_diff.npy
  5) {persona}_L{L}_log_reg.npy
  6) {persona}_L{L}_fisher.npy
  7) {persona}_L{L}_pca.npy
  8) {persona}_L{L}_ica.npy

If multiple files exist, the first in this order is returned and
the selected method is reported.
"""

from pathlib import Path
from typing import Optional, Tuple, Dict, List


DEFAULT_PREFERENCE_ORDER: List[str] = [
    "{persona}_pos_layer{layer}.npy",
    "{persona}_L{layer}.npy",
    "{persona}_L{layer}_mean_diff.npy",
    "{persona}_L{layer}_whitened_mean_diff.npy",
    "{persona}_L{layer}_log_reg.npy",
    "{persona}_L{layer}_fisher.npy",
    "{persona}_L{layer}_pca.npy",
    "{persona}_L{layer}_ica.npy",
]


def resolve_vector_file(
    persona_id: str,
    layer: int,
    vectors_dir: Path,
    preference_order: Optional[List[str]] = None,
) -> Tuple[Optional[Path], Optional[str]]:
    """
    Resolve a vector file path for a given persona and layer by trying
    multiple filename patterns in priority order.

    Returns (path, method_used) where method_used is a short tag derived
    from the matched pattern (e.g., 'pos_layer', 'canonical', 'mean_diff', etc.).
    If no file is found, returns (None, None).
    """
    patterns = preference_order or DEFAULT_PREFERENCE_ORDER
    for pattern in patterns:
        filename = pattern.format(persona=persona_id, layer=layer)
        candidate = vectors_dir / filename
        if candidate.exists():
            # Derive a method tag from the pattern for logging/metadata
            if "pos_layer" in pattern:
                method = "pos_layer"
            elif pattern.endswith("_L{layer}.npy") or pattern.endswith("{persona}_L{layer}.npy"):
                method = "canonical"
            elif "mean_diff" in pattern and "whitened" not in pattern:
                method = "mean_diff"
            elif "whitened_mean_diff" in pattern:
                method = "whitened_mean_diff"
            elif "log_reg" in pattern:
                method = "log_reg"
            elif "fisher" in pattern:
                method = "fisher"
            elif "pca" in pattern:
                method = "pca"
            elif "ica" in pattern:
                method = "ica"
            else:
                method = "unknown"
            return candidate, method
    return None, None


def load_vectors_for_persona(
    persona_id: str,
    layers: List[int],
    vectors_dir: Path,
    preference_order: Optional[List[str]] = None,
) -> Dict[int, Path]:
    """
    Resolve vector file paths for all requested layers for a persona.
    Returns a dict layer -> path for layers that exist.
    """
    available: Dict[int, Path] = {}
    for layer in layers:
        p, _ = resolve_vector_file(persona_id, layer, vectors_dir, preference_order)
        if p is not None:
            available[layer] = p
    return available


